#!/usr/bin/env python3
"""P0 relay guard + zero-value alert for sub-convert (2026-12-28).

Two failure modes, both seen live:
1. Overwrite: a run that produced no relay output (aux yielded zero
   usable nodes / every exit dead) overwrote featured_relay with []
   and rebuilt the converted YAML without the relay group
   (2026-11-13 incident; guard written 2026-12-03, deployed now,
   adapted to the Dec-8 simple architecture).
2. Silence: 2026-12-25 20:31 exit credentials rotated, relay count
   went 11/11 -> 0/11 and stayed zero for 3 days. Probes ran every
   cycle and concluded "no alive exit" every time, but nothing
   alerted. Zero-value alert: relay==0 or exit alive==0 sustained
   >30 min -> one plain-language mail; still bad -> re-report at
   most every 6h; recovery -> one recovery mail.
"""
import json
import os
import sys
import time

BASE = "/Users/zin/sub-convert"
STATE_PATH = os.path.join(BASE, "data", "relay_zero_alert.json")
ZERO_THRESHOLD_SEC = 30 * 60
REALERT_SEC = 6 * 3600


def _fmt_ts(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def merge_preserved_relay(new_text, old_text):
    """Carry the previous 精选中继 group and its chain/relay proxies
    into a freshly built YAML. Returns merged text or None when the
    old YAML has no complete relay set or a name would collide
    (caller then keeps only the meta rows)."""
    try:
        import yaml
        new_doc = yaml.safe_load(new_text)
        old_doc = yaml.safe_load(old_text)
    except Exception:
        return None
    if not isinstance(new_doc, dict) or not isinstance(old_doc, dict):
        return None
    old_groups = [g for g in (old_doc.get("proxy-groups") or [])
                  if isinstance(g, dict)]
    relay_group = next((g for g in old_groups
                        if g.get("name") == "精选中继"), None)
    if not relay_group:
        return None
    chain_names = [n for n in (relay_group.get("proxies") or [])
                   if isinstance(n, str)]
    if not chain_names:
        return None
    old_proxies = {p.get("name"): p
                   for p in (old_doc.get("proxies") or [])
                   if isinstance(p, dict)}
    carry, queue, seen = [], list(chain_names), set()
    while queue:
        name = queue.pop(0)
        if name in seen:
            continue
        seen.add(name)
        proxy = old_proxies.get(name)
        if proxy is None:
            return None  # dangling dialer-proxy: old set is broken
        carry.append(proxy)
        dialer = proxy.get("dialer-proxy")
        if isinstance(dialer, str):
            queue.append(dialer)
    new_proxies = [p for p in (new_doc.get("proxies") or [])
                   if isinstance(p, dict)]
    new_names = {p.get("name") for p in new_proxies}
    if any(p.get("name") in new_names for p in carry):
        return None
    new_groups = [g for g in (new_doc.get("proxy-groups") or [])
                  if isinstance(g, dict)]
    if any(g.get("name") == "精选中继" for g in new_groups):
        return None
    old_refs = {g.get("name") for g in old_groups
                if "精选中继" in (g.get("proxies") or [])}
    for group in new_groups:
        members = group.get("proxies")
        if (group.get("name") in old_refs
                and isinstance(members, list)
                and "精选中继" not in members):
            members.append("精选中继")
    new_doc["proxies"] = new_proxies + carry
    new_doc["proxy-groups"] = new_groups + [relay_group]
    return yaml.safe_dump(new_doc, allow_unicode=True, sort_keys=False)


def decide(state, bad, now):
    """Pure zero-alert state machine.

    Returns (action, new_state); action in
    None | 'alert' | 'realert' | 'recovery'. Caller sends mail for
    non-None actions and only persists alerted markers on success
    (see check_zero); decide() itself is side-effect free.
    """
    st = dict(state or {})
    if not bad:
        if st.get("alerted_at"):
            return "recovery", {}
        return None, {}
    zero_since = st.get("zero_since") or now
    st["zero_since"] = zero_since
    if now - zero_since < ZERO_THRESHOLD_SEC:
        return None, st
    if not st.get("alerted_at"):
        st["alerted_at"] = now
        st["last_alert_at"] = now
        return "alert", st
    if now - st.get("last_alert_at", 0) >= REALERT_SEC:
        st["last_alert_at"] = now
        return "realert", st
    return None, st


def _send_mail(subject, body):
    """Existing QQ channel: portscan's send_mail (tx mail api)."""
    sys.path.insert(0, os.path.expanduser("~/portscan"))
    import portscan
    portscan.send_mail(subject, body)


def _load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def check_zero(relay_total, exit_alive, exit_total, builtin_alive=0,
               pool_alive=0, now=None, send_mail_fn=None,
               state_path=None, log=print):
    """Called every watch cycle with the current counts.

    bad := relay_total == 0 or exit_alive == 0 (with exits known).
    Returns the action taken (or None). Mail failure does not
    advance alerted markers, so the next cycle retries.
    """
    now = now if now is not None else time.time()
    state_path = state_path or STATE_PATH
    send = send_mail_fn or _send_mail
    bad = relay_total == 0 or (exit_total > 0 and exit_alive == 0)
    state = _load_state(state_path)
    if not bad:
        state["last_good"] = {
            "at": now, "relay": relay_total,
            "exit_alive": exit_alive, "exit_total": exit_total}
    action, new_state = decide(
        {k: v for k, v in state.items() if k != "last_good"}, bad, now)
    if not bad:
        new_state["last_good"] = state["last_good"]
    else:
        new_state["last_good"] = state.get("last_good")
    if action is None:
        _save_state(state_path, new_state)
        return None

    zero_since = state.get("zero_since") or now
    last_good = state.get("last_good") or {}
    cur = (f"relay {relay_total}（内置 {builtin_alive} + "
           f"公共池 {pool_alive}），出口存活 {exit_alive}/{exit_total}")
    if action in ("alert", "realert"):
        mins = int((now - zero_since) // 60)
        subject = (f"[sub-convert] 中继归零已持续{mins}分钟｜"
                   f"relay {relay_total} 出口{exit_alive}/{exit_total}")
        lines = [
            f"结论：中继已归零 {mins} 分钟，订阅里的中继链当前不可用。",
            "请处理：多半是出口凭据轮换或出口订阅源失效，"
            "查 sub-convert 的 vps_source_url 是否还拉得到新节点。",
            "",
            f"开始时刻：{_fmt_ts(zero_since)}",
            f"当前：{cur}",
        ]
        if last_good:
            lines.append(
                f"上次正常：{_fmt_ts(last_good['at'])}，"
                f"relay {last_good['relay']}，出口存活 "
                f"{last_good['exit_alive']}/{last_good['exit_total']}")
        lines += [
            "",
            "自动探测仍在每轮跑，出口恢复后会自动补池并另发恢复邮件；"
            "持续异常最多每 6 小时重报一次。P0 守卫已保留上一轮"
            "订阅内容，不会被空产出覆盖清空。",
        ]
    else:  # recovery
        dur_min = int((now - zero_since) // 60)
        subject = (f"[sub-convert] 中继已恢复｜relay {relay_total} "
                   f"出口{exit_alive}/{exit_total}")
        lines = [
            f"结论：中继已恢复，归零共持续约 {dur_min} 分钟。",
            "",
            f"归零开始：{_fmt_ts(zero_since)}",
            f"恢复时刻：{_fmt_ts(now)}",
            f"当前：{cur}",
            "",
            "无需处理，公共池链靠后续探测自动补。",
        ]
    try:
        send(subject, "\n".join(lines))
    except Exception as e:
        log(f"relay zero-alert mail failed ({action}): {e}; retry next cycle")
        # keep zero_since/last_good, drop alerted markers -> retry
        retry_state = {"zero_since": zero_since,
                       "last_good": state.get("last_good")}
        if state.get("alerted_at"):
            retry_state["alerted_at"] = state["alerted_at"]
            retry_state["last_alert_at"] = state.get("last_alert_at", 0)
        _save_state(state_path, retry_state)
        return None
    log(f"relay zero-alert mail sent: {action}")
    _save_state(state_path, new_state)
    return action
