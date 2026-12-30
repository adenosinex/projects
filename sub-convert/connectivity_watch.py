#!/usr/bin/env python3
"""Continuous connectivity watch for two own subscriptions:
  vps_sub  = shoc + debi
  own_sub  = Mac + Huawei + nc + UR-墨西哥城家宽 (dialer = fastest
             alive shoc node from vps_sub)

Every cycle (LaunchAgent, 5 min), non-blocking: refresh sources,
gen204 delay-test every node, prune at >=2 consecutive fails, restore
on success, rebuild YAMLs (write-on-change). Speed ranking comes from
manual tests; this watch only gates connectivity.
"""
import json
import os
import queue
import sys
import threading
import time

BASE = "/Users/zin/sub-convert"
sys.path.insert(0, BASE)
import convert as converter
import relay_guard
import parser as subparser
import runner
import store

RUN_DIR = os.path.join(BASE, "run-conn")
STATE_PATH = os.path.join(BASE, "data", "connectivity.json")
LAYOUT_PATH = os.path.join(BASE, "data", "sub_layout.json")
TEMPLATE_RAW = os.path.join(BASE, "data", "template_raw.yaml")
FAIL_LIMIT = 1
WORKERS = 4


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def load_layout():
    with open(LAYOUT_PATH, encoding="utf-8") as f:
        return json.load(f)


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_PATH)


def refresh_sources(layout):
    vps_url = layout.get("vps_source_url")
    if vps_url:
        try:
            text = subparser.fetch_url(vps_url, timeout=30)
            nodes = subparser.filter_real_nodes(
                subparser.parse_subscription_text(text))
            sid = layout["vps_sub"]
            store.save_sub(store.get_sub_meta(sid), nodes)
            store.update_sub_meta(sid, node_count=len(nodes))
            log(f"vps source: {len(nodes)} nodes")
        except Exception as e:
            log("vps source refresh failed:", e)
    own_nodes = []
    for src in layout.get("own_sources", []):
        try:
            if src.startswith("url:"):
                text = subparser.fetch_url(src[4:], timeout=30)
            else:
                with open(src, encoding="utf-8") as f:
                    text = f.read()
            own_nodes += subparser.filter_real_nodes(
                subparser.parse_subscription_text(text))
        except Exception as e:
            log("own source failed:", src[:40], e)
    if own_nodes:
        sid = layout["own_sub"]
        store.save_sub(store.get_sub_meta(sid), own_nodes)
        store.update_sub_meta(sid, node_count=len(own_nodes))
        log(f"own source: {len(own_nodes)} nodes")


def delay_test_all(proxies):
    proxies = runner._dedupe_names([dict(p) for p in proxies])
    if not proxies:
        return {}
    os.makedirs(RUN_DIR, exist_ok=True)
    runner._kill_stray(RUN_DIR)
    expect = proxies[0]["name"]
    procs = []
    results = {}
    lock = threading.Lock()
    q = queue.Queue()
    for p in proxies:
        q.put(p["name"])

    def worker(wid):
        mixed, ctrl = runner._ports(wid)
        proxy_url = "http://127.0.0.1:%d" % mixed
        while True:
            try:
                name = q.get_nowait()
            except queue.Empty:
                return
            alive, ms = False, None
            for _attempt in range(2):
                try:
                    runner.switch_proxy(ctrl, name)
                    time.sleep(0.3)
                    r = runner.delay_test(proxy_url)
                    alive = bool(r.get("alive"))
                    if r.get("time_s") is not None:
                        ms = int(r["time_s"] * 1000)
                except Exception:
                    alive = False
                if alive:
                    break
            with lock:
                results[name] = (alive, ms)

    try:
        for wid in range(WORKERS):
            runner.build_config([dict(p) for p in proxies], RUN_DIR, wid)
        for wid in range(WORKERS):
            procs.append(runner.start_mihomo(RUN_DIR, wid, expect_name=expect))
        threads = [threading.Thread(target=worker, args=(wid,))
                   for wid in range(WORKERS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        for proc in procs:
            try:
                runner.stop_mihomo(proc, None)
            except Exception:
                pass
    return results


def template_doc():
    try:
        with open(TEMPLATE_RAW, encoding="utf-8") as f:
            return subparser.extract_yaml_doc(f.read())
    except Exception:
        return None


def fastest_shoc_dialer(layout, state):
    sid = layout["vps_sub"]
    meta = store.get_sub_meta(sid) or {}
    speeds = {}
    for r in meta.get("last_results") or []:
        if r.get("kind") != "chain" and r.get("status") in ("ok", "slow"):
            speeds[r.get("name")] = r.get("download_bps") or 0
    best, best_sp = None, -1
    for n in store.get_sub_nodes(sid) or []:
        name = str(n.get("name", ""))
        if "shoc" not in name.lower():
            continue
        if state.get(f"{sid}:{name}", {}).get("fails", 0) >= FAIL_LIMIT:
            continue
        sp = speeds.get(name, 0)
        if sp > best_sp:
            best, best_sp = n, sp
    if best is None:
        return None
    p = dict(best)
    p["name"] = str(best["name"]) + converter.speed_suffix(
        best_sp if best_sp > 0 else None)
    return p


def rebuild_sub(sub_id, layout, state, tdoc):
    meta = store.get_sub_meta(sub_id)
    nodes = store.get_sub_nodes(sub_id) or []
    real = subparser.filter_real_nodes(nodes)
    alive = {str(n.get("name", "")) for n in real
             if state.get(f"{sub_id}:{n.get('name')}", {}).get("fails", 0)
             < FAIL_LIMIT
             and not state.get(f"{sub_id}:{n.get('name')}", {})
             .get("traffic_dead")}
    aux_nodes = []
    aux_id = meta.get("aux_sub_id") or ""
    if aux_id:
        aux_nodes = subparser.filter_real_nodes(
            store.get_sub_nodes(aux_id) or [])
    direct, chains = [], []
    for r in meta.get("last_results") or []:
        rr = dict(r)
        rr.setdefault("role", "main")
        rr["download"] = {"speed_bps": r.get("download_bps")}
        rr["delay"] = {"time_s": (r.get("delay_ms") or 0) / 1000.0}
        if r.get("kind") == "chain":
            chains.append(rr)
        else:
            direct.append(rr)
    if aux_id:
        aux_meta = store.get_sub_meta(aux_id) or {}
        for r in aux_meta.get("last_results") or []:
            if r.get("kind") == "chain":
                continue
            rr = dict(r)
            rr["role"] = "aux"
            rr["download"] = {"speed_bps": r.get("download_bps")}
            rr["delay"] = {"time_s": (r.get("delay_ms") or 0) / 1000.0}
            direct.append(rr)
    by_name = {str(n.get("name", "")): n for n in real}
    chain_proxies = []
    for r in chains:
        exit_node = by_name.get(r.get("exit", ""))
        if exit_node is None or not r.get("relay"):
            continue
        p = dict(exit_node)
        p["name"] = r["name"]
        p["dialer-proxy"] = r["relay"]
        chain_proxies.append(p)
    manual = bool(meta.get("manual"))
    dialer = fastest_shoc_dialer(layout, state) if manual else None
    text, featured_rows, relay_rows = converter.build_simple_yaml(
        real, aux_nodes, direct, chains, chain_proxies,
        template_doc=tdoc, alive_names=alive, manual=manual,
        dialer_proxy=dialer)
    cpath = store.converted_path(sub_id)
    old_text = ""
    if os.path.exists(cpath):
        with open(cpath, encoding="utf-8") as f:
            old_text = f.read()
    # P0 relay guard (deployed 2026-12-28): an empty-output round
    # must not clear the subscription. All exits dead (e.g. rotated
    # credentials, 2026-12-25) keeps the previous YAML untouched
    # until a round produces alive nodes again; empty relay_rows
    # keeps the previous featured_relay meta + 精选中继 group.
    prev_relay_rows = meta.get("featured_relay") or []
    if real and not alive and old_text:
        log(f"guard: {meta.get('name')} alive 0/{len(real)}; "
            "keeping previous YAML/meta, not overwriting")
        return 0, len(real)
    if not relay_rows and prev_relay_rows:
        merged = relay_guard.merge_preserved_relay(text, old_text) \
            if old_text else None
        if merged:
            text = merged
        relay_rows = prev_relay_rows
        log(f"guard: {meta.get('name')} relay_rows empty; preserved "
            f"previous featured_relay ({len(prev_relay_rows)} chains)")
    if old_text != text:
        with open(cpath, "w", encoding="utf-8") as f:
            f.write(text)
    store.update_sub_meta(sub_id, featured=featured_rows,
                          featured_relay=relay_rows)
    return len(alive), len(real)


def main():
    runner.DELAY_TIMEOUT = 5
    store.init()
    if store.lock_held():
        log("manual test running; skip cycle")
        return
    layout = load_layout()
    state = load_state()
    with store.TestLock():
        refresh_sources(layout)
        tdoc = template_doc()
        for key in ("vps_sub", "own_sub"):
            sub_id = layout[key]
            meta = store.get_sub_meta(sub_id)
            if meta is None:
                continue
            nodes = subparser.filter_real_nodes(
                store.get_sub_nodes(sub_id) or [])
            results = delay_test_all(nodes)
            now = store.now_iso()
            alive_before = {str(n.get("name", "")) for n in nodes
                            if state.get(f"{sub_id}:{n.get('name')}", {})
                            .get("fails", 0) < FAIL_LIMIT}
            for n in nodes:
                name = str(n.get("name", ""))
                k = f"{sub_id}:{name}"
                alive, ms = results.get(name, (False, None))
                ent = state.get(k, {"fails": 0})
                if alive:
                    ent["fails"] = 0
                    ent["last_ok"] = now
                    ent["delay_ms"] = ms
                else:
                    ent["fails"] = ent.get("fails", 0) + 1
                ent["last_check"] = now
                state[k] = ent
            alive_after = {str(n.get("name", "")) for n in nodes
                           if state.get(f"{sub_id}:{n.get('name')}", {})
                           .get("fails", 0) < FAIL_LIMIT
                           and not state.get(f"{sub_id}:{n.get('name')}", {})
                           .get("traffic_dead")}
            pruned = alive_before - alive_after
            restored = alive_after - alive_before
            a, t = rebuild_sub(sub_id, layout, state, tdoc)
            log(f"{meta.get('name')}: alive {a}/{t}"
                + (f" pruned={sorted(pruned)}" if pruned else "")
                + (f" restored={sorted(restored)}" if restored else ""))
        try:
            import relay_probe
            relay_probe.maybe_run(layout, state, delay_test_all)
        except Exception as e:
            log("relay pool automation failed:", e)
        save_state(state)
    log("cycle done")


if __name__ == "__main__":
    main()
