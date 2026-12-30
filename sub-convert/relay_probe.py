#!/usr/bin/env python3
"""Relay-pool automation for the vps subscription (shoc+debi).

Built-in relay/exit-expansion nodes are the E·/F·/CDN nodes in the vps
source. The connectivity watch counts how many relays are usable
(built-in alive + supplemental pool chains alive); below MIN_RELAYS a
probe runs (cooldown + file lock): re-pull the vps source, fetch the
free relay source, delay-test candidates, keep the best as dialer-proxy
fronts for the best alive own exit, persist the pool and inject the
chain nodes into the converted vps YAML (flat list, 节点选择 only).
Probe failure keeps the old pool; nothing is ever cleared on failure.
"""
import fcntl
import json
import os
import re
import sys
import time

BASE = "/Users/zin/sub-convert"
sys.path.insert(0, BASE)
import parser as subparser
import relay_guard
import store

POOL_PATH = os.path.join(BASE, "data", "relay_pool.json")
STATE_PATH = os.path.join(BASE, "data", "relay_pool_state.json")
LOG_PATH = os.path.join(BASE, "data", "relay_probe.log")
LOCK_PATH = os.path.join(BASE, "data", ".relay_probe.lock")

MIN_RELAYS = 9          # total (builtin + pool) floor
MIN_POOL_ALIVE = 3      # pool chains kept alive normally (target 3-4)
COOLDOWN_SEC = 1800
URGENT_COOLDOWN_SEC = 600   # when pool below target
MAX_DELAY_MS = 1800
MAX_POOL = 6
MAX_CHAIN_TRIES = 72    # relay x exit-protocol x ip combos per round
MAX_RELAYS_TRIED = 6    # distinct relays crossed with exit protocols
MAX_CANDIDATES = 120
# exit-protocol rotation preference for pool chains: UDP-class first
# (TUIC > Hy2 > AnyTLS, matrix-tested 2026-12-15). Trojan/VLESS-WS are
# excluded from pool rotation (TCP+TLS over a relay = slow/flaky);
# they remain as built-in direct nodes.
EXIT_PROTOCOL_ORDER = {"TUIC": 0, "Hy2": 1, "AnyTLS": 2, "Trojan": 3,
                       "VLESS-WS": 4, "REALITY": 5, "VLESS": 6}
POOL_PROTOCOLS = {"TUIC", "Hy2", "AnyTLS"}
# HK free relays have no IPv6 egress; exits get an IPv4 variant
# (same node, server swapped, SNI unchanged) so HK relays can chain.
EXIT_V4_SERVER = "debi4.zin7.de"
REGION_ORDER = ("HK", "TW", "JP", "SG", "KR", "OTHER")
REGION_CN = {"HK": "香港", "TW": "台湾", "JP": "日本", "SG": "新加坡",
             "KR": "韩国", "OTHER": "其他"}
RELAY_PREFIXES = ("E·", "F·", "CDN")
FREE_SOURCES = [
    "https://cdn.jsdelivr.net/gh/peasoft/NoMoreWalls@master/list.meta.yml",
    "https://raw.githubusercontent.com/peasoft/NoMoreWalls/master/list.meta.yml",
]
REGION_HINTS = ("香港", "台湾", "台灣", "日本", "新加坡", "韩国", "韓國",
                "HK", "TW", "JP", "SG", "KR", "HKG", "TWN")
OK_TYPES = {"anytls", "vless", "hysteria2", "ss", "trojan", "vmess"}


def log(*a):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_pool():
    return _load_json(POOL_PATH, {"relays": [], "chains": []})


def builtin_relays(layout, state):
    """(alive_names, all_names) of E·/F·/CDN nodes in the vps sub."""
    sid = layout["vps_sub"]
    nodes = subparser.filter_real_nodes(store.get_sub_nodes(sid) or [])
    names = [str(n.get("name", "")) for n in nodes
             if str(n.get("name", "")).startswith(RELAY_PREFIXES)]
    alive = [n for n in names
             if state.get(f"{sid}:{n}", {}).get("fails", 0) < 1
             and not state.get(f"{sid}:{n}", {}).get("traffic_dead")]
    return alive, names


def pool_alive_count(pool):
    return sum(1 for c in pool.get("chains", []) if c.get("alive"))


def count_relays(layout, state, pool=None):
    pool = pool if pool is not None else load_pool()
    alive, _ = builtin_relays(layout, state)
    return len(alive) + pool_alive_count(pool), alive


def inject_pool(layout):
    """Append pool relay+chain proxies into converted vps YAML."""
    import yaml
    pool = load_pool()
    chains = [c for c in pool.get("chains", []) if c.get("alive")]
    if not chains:
        return 0
    cpath = store.converted_path(layout["vps_sub"])
    if not os.path.exists(cpath):
        return 0
    with open(cpath, encoding="utf-8") as f:
        doc = yaml.safe_load(f)
    relay_by_name = {str(r.get("name", "")): r
                     for r in pool.get("relays", [])}
    current_names = {c["proxy"]["name"] for c in chains} | \
        {c["proxy"].get("dialer-proxy", "") for c in chains}
    # drop stale pool entries (old naming / dead chains / orphan
    # relays) and refresh current ones from the pool file
    proxies = [p for p in (doc.get("proxies") or [])
               if str(p.get("name", "")) not in current_names
               and not _is_pool_chain_name(str(p.get("name", "")))
               and not (str(p.get("name", "")).startswith("中继池·")
                        and "→" not in str(p.get("name", "")))]
    added = []
    for c in chains:
        cp = c["proxy"]
        relay = relay_by_name.get(cp.get("dialer-proxy", ""))
        if relay is not None and \
                relay["name"] not in {p.get("name") for p in proxies}:
            proxies.append(dict(relay))
        proxies.append(dict(cp))
        added.append(cp["name"])
    doc["proxies"] = proxies
    # shoc-exit chains first, then existing order, debi-exit chains last
    ordered = sorted(chains, key=_chain_rank)
    shoc_names = [c["proxy"]["name"] for c in ordered
                  if _is_shoc_exit(c)]
    other_names = [c["proxy"]["name"] for c in ordered
                   if not _is_shoc_exit(c)]
    for g in doc.get("proxy-groups") or []:
        if g.get("name") == "节点选择":
            pool_names = set(shoc_names + other_names)
            names = [n for n in (g.get("proxies") or [])
                     if n != "DIRECT" and n not in pool_names
                     and not _is_pool_chain_name(str(n))]
            g["proxies"] = shoc_names + names + other_names + ["DIRECT"]
    text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    with open(cpath, encoding="utf-8") as f:
        old = f.read()
    if old != text:
        with open(cpath, "w", encoding="utf-8") as f:
            f.write(text)
    return len(added)


def _is_pool_chain_name(name):
    """Current （地区→shoc·协议） or legacy （中继池·…→…出口） pool chain."""
    return "→" in name and (
        name.startswith("中继池") or bool(re.match(
            r"^(香港|台湾|日本|新加坡|韩国|其他)(-\d+)?→(shoc|debi)·",
            name)))


def _is_shoc_exit(chain):
    return "shoc" in str(chain.get("exit_name", "")).lower() or \
        "shoc" in str(chain.get("proxy", {}).get("name", "")).lower()


def _exit_protocol(name, node_type=""):
    """Classify an exit node into a rotation protocol bucket."""
    low = str(name).lower()
    if "hy2" in low or "hysteria" in low:
        return "Hy2"
    if "tuic" in low:
        return "TUIC"
    if "trojan" in low:
        return "Trojan"
    if "anytls" in low:
        return "AnyTLS"
    if "vless" in low and ("ws" in low or "websocket" in low):
        return "VLESS-WS"
    if "reality" in low:
        return "REALITY"
    if "vless" in low:
        return "VLESS"
    t = str(node_type).lower()
    return {"hysteria2": "Hy2", "tuic": "TUIC", "trojan": "Trojan",
            "anytls": "AnyTLS", "vless": "VLESS"}.get(t, t.upper() or "?")


def _relay_region(name):
    s = str(name)
    if "香港" in s or "HKG" in s or re.search(r"(?<![A-Z])HK(?![A-Z])", s):
        return "HK"
    if "台湾" in s or "台灣" in s or "TWN" in s or \
            re.search(r"(?<![A-Z])TW(?![A-Z])", s):
        return "TW"
    if "日本" in s or re.search(r"(?<![A-Z])JP(?![A-Z])", s):
        return "JP"
    if "新加坡" in s or re.search(r"(?<![A-Z])SG(?![A-Z])", s):
        return "SG"
    if "韩国" in s or "韓國" in s or re.search(r"(?<![A-Z])KR(?![A-Z])", s):
        return "KR"
    return "OTHER"


def _chain_protocol(chain):
    return chain.get("exit_protocol") or _exit_protocol(
        chain.get("exit_name", ""))


def _chain_region(chain):
    return chain.get("relay_region") or _relay_region(
        chain.get("relay_name", ""))


def _chain_rank(chain):
    """shoc-exit chains first (protocol rotation order), then delay;
    debi-exit chains last."""
    return (0 if _is_shoc_exit(chain) else 1,
            EXIT_PROTOCOL_ORDER.get(_chain_protocol(chain), 9),
            chain.get("chain_delay_ms") or 99999)


def _diverse_order(scored):
    """Round-robin delay-sorted candidates across regions so HK/TW/JP…
    all reach chain verification instead of the fastest region filling
    every slot."""
    buckets = {r: [] for r in REGION_ORDER}
    for item in scored:
        buckets[_relay_region(item[1].get("name", ""))].append(item)
    out = []
    while any(buckets.values()):
        for r in REGION_ORDER:
            if buckets[r]:
                out.append(buckets[r].pop(0))
    return out


def _select_diverse(chains, relay_map, limit=MAX_POOL):
    """Greedy pick of alive chains: shoc exit first, each exit protocol
    at most once before any repeat, relay regions balanced (HK/TW both
    represented when available), one chain per relay server. Penalties
    relax automatically when candidates run out (duplicate protocol /
    same region / debi exit are taken only if nothing better remains).
    """
    pool = [c for c in chains if c.get("alive")
            and _chain_protocol(c) in POOL_PROTOCOLS]
    picked, used_relays = [], set()
    used_protocols, region_counts = set(), {}
    while pool and len(picked) < limit:
        # reserve the last slot for one debi-exit chain (kept always,
        # shoc remains the priority for every other slot)
        debi_picked = any(not _is_shoc_exit(c) for c in picked)
        reserve_debi = (not debi_picked and len(picked) == limit - 1
                        and any(not _is_shoc_exit(c) for c in pool))
        def penalty(c):
            if reserve_debi and _is_shoc_exit(c):
                return None
            if debi_picked and not _is_shoc_exit(c):
                return None  # at most one debi-exit chain
            relay = relay_map.get(c.get("relay_name"), {})
            key = (relay.get("server"), relay.get("port"))
            if key != (None, None) and key in used_relays:
                return None
            p = 0
            if not _is_shoc_exit(c):
                p += 100
            elif _chain_protocol(c) in used_protocols:
                p += 50
            p += region_counts.get(_chain_region(c), 0) * 10
            p += (c.get("chain_delay_ms") or 9999) / 1000.0
            return p
        scored = [(penalty(c), i, c) for i, c in enumerate(pool)]
        scored = [s for s in scored if s[0] is not None]
        if not scored:
            break
        _, _, best = min(scored, key=lambda s: (s[0], s[1]))
        pool.remove(best)
        relay = relay_map.get(best.get("relay_name"), {})
        used_relays.add((relay.get("server"), relay.get("port")))
        if _is_shoc_exit(best):
            used_protocols.add(_chain_protocol(best))
        region_counts[_chain_region(best)] = \
            region_counts.get(_chain_region(best), 0) + 1
        picked.append(best)
    return sorted(picked, key=_chain_rank)


def _exit_ip(node):
    server = str(node.get("server", ""))
    if server == EXIT_V4_SERVER or re.match(r"^\d+\.\d+\.\d+\.\d+$", server):
        return "v4"
    return "v6"


def _exit_variants(node):
    """Original exit plus an IPv4 variant (server=debi4.zin7.de, SNI
    and credentials unchanged) so relays without IPv6 egress (HK
    free nodes) can still chain to the exit."""
    variants = [dict(node)]
    if _exit_ip(node) != "v4":
        v4 = dict(node)
        v4["server"] = EXIT_V4_SERVER
        variants.append(v4)
    return variants


def _exit_candidates(layout, state):
    """Alive own exits, shoc first: F·debi转shoc nodes are the shoc
    exit; debi direct nodes are fallback only."""
    sid = layout["vps_sub"]
    nodes = subparser.filter_real_nodes(store.get_sub_nodes(sid) or [])
    alive = [n for n in nodes
             if state.get(f"{sid}:{n.get('name')}", {}).get("fails", 0) < 1
             and not state.get(f"{sid}:{n.get('name')}", {})
             .get("traffic_dead")]
    def rank(n):
        name = str(n.get("name", ""))
        low = name.lower()
        score = 0
        if "shoc" in low:
            score += 16
        if name.startswith("F·"):
            score += 8
        if "v6" in low:
            score += 2
        if "hy2" in low:
            score += 1
        if name.startswith("CDN"):
            score -= 8
        return -score
    return sorted(alive, key=rank)


def _best_exit(layout, state):
    cands = _exit_candidates(layout, state)
    return cands[0] if cands else None


def _chain_name(region, tag, proto, taken):
    """Pool chain display name: 地区→出口·协议, e.g. 台湾→shoc·Hy2,
    香港→shoc·TUIC. 出口标 shoc/debi 本身, 不带中转机名."""
    base = f"{REGION_CN.get(region, '其他')}→{tag}·{proto}"
    name, i = base, 2
    while name in taken:
        name = f"{base}-{i}"
        i += 1
    taken.add(name)
    return name


def _canonicalize_chain_names(chains):
    """Rename kept chains to 地区→出口·协议 (covers merged old pool)."""
    taken = set()
    for c in sorted(chains, key=_chain_rank):
        tag = "shoc" if _is_shoc_exit(c) else "debi"
        c["proxy"]["name"] = _chain_name(
            _chain_region(c), tag, _chain_protocol(c), taken)
        c["relay_region"] = _chain_region(c)
        c["exit_protocol"] = _chain_protocol(c)
        c["exit_ip"] = c.get("exit_ip") or _exit_ip(c["proxy"])
    return chains


def _short(name):
    s = re.sub(r"[^\w\u4e00-\u9fff·\- ]", "", str(name)).strip()
    return s[:18] or "relay"


def probe(layout, state, delay_test_all, force=False):
    """One probe round. Returns dict summary; keeps old pool on failure."""
    st = _load_json(STATE_PATH, {})
    now = time.time()
    urgent = pool_alive_count(load_pool()) < MIN_POOL_ALIVE
    cooldown = URGENT_COOLDOWN_SEC if urgent else COOLDOWN_SEC
    if not force and now - st.get("last_probe_at", 0) < cooldown:
        log("probe skipped: cooldown")
        return {"skipped": "cooldown"}
    lock_f = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("probe skipped: lock held")
        return {"skipped": "lock"}
    try:
        st["last_probe_at"] = now
        _save_json(STATE_PATH, st)
        # 1) re-pull vps source so relay nodes are fresh
        try:
            text = subparser.fetch_url(layout["vps_source_url"], timeout=30)
            nodes = subparser.filter_real_nodes(
                subparser.parse_subscription_text(text))
            sid = layout["vps_sub"]
            store.save_sub(store.get_sub_meta(sid), nodes)
            store.update_sub_meta(sid, node_count=len(nodes))
            log(f"probe: vps source re-pulled, {len(nodes)} nodes")
        except Exception as e:
            log("probe: vps source re-pull failed:", e)
        # 2) free relay candidates
        cands = []
        for url in FREE_SOURCES:
            try:
                text = subparser.fetch_url(url, timeout=30)
                all_nodes = subparser.filter_real_nodes(
                    subparser.parse_subscription_text(text))
                cands = [n for n in all_nodes
                         if str(n.get("type", "")).lower() in OK_TYPES
                         and any(h in str(n.get("name", ""))
                                 for h in REGION_HINTS)]
                if cands:
                    log(f"probe: free source {len(all_nodes)} nodes, "
                        f"{len(cands)} region candidates")
                    break
            except Exception as e:
                log("probe: free source failed:", url.split("/")[2], e)
        if not cands:
            log("probe: no candidates; keep old pool")
            return {"ok": False, "reason": "no_candidates"}
        # region round-robin before the cap so one region cannot
        # crowd the others out of delay testing
        cands = [n for _, n in _diverse_order(
            [(0, n) for n in cands])][:MAX_CANDIDATES]
        results = delay_test_all(cands)
        scored = []
        for n in cands:
            alive, ms = results.get(str(n.get("name", "")), (False, None))
            if alive and ms is not None and ms <= MAX_DELAY_MS:
                scored.append((ms, n))
        scored.sort(key=lambda x: x[0])
        log(f"probe: candidates alive<={MAX_DELAY_MS}ms: {len(scored)}")
        exits = _exit_candidates(layout, state)
        if not scored or not exits:
            log("probe: no usable relay or no alive exit; keep old pool")
            return {"ok": False, "reason": "none_usable"}
        # shoc exits first (F·debi转shoc), one per pool protocol for
        # rotation (TUIC/Hy2/AnyTLS only); one debi chain always kept.
        shoc_all = [e for e in exits
                    if "shoc" in str(e.get("name", "")).lower()
                    and _exit_protocol(e.get("name", ""),
                                       e.get("type", "")) in POOL_PROTOCOLS]
        shoc_all.sort(key=lambda e: EXIT_PROTOCOL_ORDER.get(
            _exit_protocol(e.get("name", ""), e.get("type", "")), 9))
        shoc_exits, seen_proto = [], set()
        for e in shoc_all:
            proto = _exit_protocol(e.get("name", ""), e.get("type", ""))
            if proto not in seen_proto:
                seen_proto.add(proto)
                shoc_exits.append(e)
        debi_exits = [e for e in exits if e not in shoc_all
                      and "shoc" not in str(e.get("name", "")).lower()
                      and not str(e.get("name", "")).startswith("CDN")
                      and _exit_protocol(e.get("name", ""),
                                         e.get("type", "")) in POOL_PROTOCOLS]
        debi_exits.sort(key=lambda e: EXIT_PROTOCOL_ORDER.get(
            _exit_protocol(e.get("name", ""), e.get("type", "")), 9))
        # one debi protocol is enough for the single kept debi chain
        debi_exits = debi_exits[:1]
        # relays in region round-robin order; cross each relay with
        # every shoc protocol, verify all combos, then pick diverse
        scored = _diverse_order(scored)
        relays, relay_map = [], {}
        for ms, n in scored[:MAX_RELAYS_TRIED]:
            base = "中继池·" + _short(n.get("name", ""))
            rname, i = base, 2
            while rname in relay_map:
                rname = f"{base}-{i}"
                i += 1
            relay = dict(n)
            relay["name"] = rname
            relays.append(relay)
            relay_map[rname] = relay
        relay_delay = {r["name"]: ms for r, (ms, _)
                       in zip(relays, scored[:MAX_RELAYS_TRIED])}

        def build_chains(exit_nodes, tag):
            chains, taken_names = [], set()
            for relay in relays:
                for exit_node in exit_nodes:
                    proto = _exit_protocol(exit_node.get("name", ""),
                                           exit_node.get("type", ""))
                    # v6 original + v4 variant: HK relays (no v6
                    # egress) only chain via the v4 variant
                    for variant in _exit_variants(exit_node):
                        if len(chains) >= MAX_CHAIN_TRIES:
                            return chains
                        ip = _exit_ip(variant)
                        chain = dict(variant)
                        chain["name"] = _chain_name(
                            _relay_region(relay["name"]), tag, proto,
                            taken_names) + "#" + ip
                        chain["dialer-proxy"] = relay["name"]
                        chains.append({
                            "proxy": chain, "relay_name": relay["name"],
                            "exit_name": str(exit_node.get("name", "")),
                            "exit_protocol": proto, "exit_ip": ip,
                            "relay_region": _relay_region(relay["name"]),
                            "relay_delay_ms": relay_delay[relay["name"]],
                            "alive": True})
            return chains

        def verify_chains(chains, extra_relays=None):
            """Two independent rounds; a chain enters the pool only
            if BOTH rounds pass (kills single-shot flaky chains)."""
            if not chains:
                return []
            proxies = (extra_relays if extra_relays is not None
                       else relays) + [c["proxy"] for c in chains]
            rounds = [delay_test_all(proxies) for _ in range(2)]
            for c in chains:
                res = [r.get(c["proxy"]["name"], (False, None))
                       for r in rounds]
                c["alive"] = all(a for a, _ in res)
                delays = [ms for a, ms in res if a and ms is not None]
                c["chain_delay_ms"] = (sum(delays) // len(delays)
                                       if delays else None)
            return chains

        chains = verify_chains(build_chains(shoc_exits, "shoc"))
        log(f"probe: shoc combos verified (2 rounds) "
            f"{sum(1 for c in chains if c['alive'])}/{len(chains)}")
        if debi_exits:
            # always keep one debi-exit chain alongside shoc priority
            extra = verify_chains(build_chains(debi_exits, "debi"))
            log(f"probe: debi combos verified (2 rounds) "
                f"{sum(1 for c in extra if c['alive'])}/{len(extra)}")
            chains = chains + extra
        kept = _select_diverse(chains, relay_map)
        log(f"probe: diverse pick {len(kept)} "
            f"{[(_chain_region(c), _chain_protocol(c), c.get('exit_ip'), _is_shoc_exit(c)) for c in kept]}")
        if not kept:
            log("probe: no chain verified; keep old pool")
            return {"ok": False, "reason": "chains_dead"}
        # merge with old pool: never shrink below previously alive count
        old_pool = load_pool()
        old_chains = [c for c in old_pool.get("chains", [])
                      if c.get("alive")
                      and _chain_protocol(c) in POOL_PROTOCOLS]
        if old_chains:
            old_relays = list(old_pool.get("relays", []))
            verify_chains(old_chains, extra_relays=old_relays)
            merged = {c["proxy"]["name"]: c for c in kept}
            relay_map = {r["name"]: r for r in relays}
            for r in old_relays:
                relay_map.setdefault(r["name"], r)
            for c in old_chains:
                if c.get("alive") and c["proxy"]["name"] not in merged:
                    merged[c["proxy"]["name"]] = c
            # diverse re-pick across new+old so stale duplicate-
            # protocol/region chains do not crowd out rotation
            kept = _select_diverse(list(merged.values()), relay_map)
            relays = [relay_map[c["relay_name"]] for c in kept
                      if c["relay_name"] in relay_map]
            log(f"probe: merged pool {len(kept)} chains "
                f"(old alive {len(old_chains)})")
        kept = _canonicalize_chain_names(kept)
        kept_relays = [r for r in relays
                       if any(c["relay_name"] == r["name"] for c in kept)]
        pool = {"updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "relays": kept_relays, "chains": kept,
                "source": "NoMoreWalls"}
        _save_json(POOL_PATH, pool)
        st["last_success_at"] = time.time()
        st["pool_size"] = len(kept)
        _save_json(STATE_PATH, st)
        log(f"probe: pool updated, {len(kept)} chains")
        return {"ok": True, "pool": len(kept)}
    finally:
        fcntl.flock(lock_f, fcntl.LOCK_UN)
        lock_f.close()


def maybe_run(layout, state, delay_test_all):
    """Called by connectivity watch each cycle after rebuild."""
    pool = load_pool()
    # re-test existing pool chains so the count is honest
    if pool.get("chains"):
        proxies = list(pool.get("relays", [])) + \
            [c["proxy"] for c in pool["chains"]]
        try:
            results = delay_test_all(proxies)
            changed = False
            for c in pool["chains"]:
                alive, ms = results.get(c["proxy"]["name"], (False, None))
                if c.get("alive") != bool(alive):
                    changed = True
                c["alive"] = bool(alive)
                c["chain_delay_ms"] = ms
            if changed:
                _save_json(POOL_PATH, pool)
        except Exception as e:
            log("pool re-test failed (keep flags):", e)
    total, builtin = count_relays(layout, state, pool)
    pool_alive = pool_alive_count(pool)
    shoc_chains = sum(1 for c in pool.get("chains", [])
                      if c.get("alive") and _is_shoc_exit(c))
    st = _load_json(STATE_PATH, {})
    st["last_count"] = total
    st["last_count_at"] = time.time()
    st["builtin_alive"] = builtin
    st["pool_alive"] = pool_alive
    st["shoc_chains_alive"] = shoc_chains
    st["pool_diversity"] = [
        {"region": _chain_region(c), "protocol": _chain_protocol(c),
         "exit_ip": c.get("exit_ip") or _exit_ip(c["proxy"]),
         "shoc": _is_shoc_exit(c), "chain_delay_ms": c.get("chain_delay_ms")}
        for c in sorted((c for c in pool.get("chains", [])
                         if c.get("alive")), key=_chain_rank)]
    _save_json(STATE_PATH, st)
    # Zero-value alert (2026-12-28): relay==0 or exit alive==0 for
    # >30 min mails once, re-reports <=6h, recovery mails once.
    try:
        sid = layout["vps_sub"]
        exit_nodes = subparser.filter_real_nodes(
            store.get_sub_nodes(sid) or [])
        exit_alive = sum(
            1 for n in exit_nodes
            if state.get(f"{sid}:{n.get('name')}", {}).get("fails", 0) < 1
            and not state.get(f"{sid}:{n.get('name')}", {})
            .get("traffic_dead"))
        relay_guard.check_zero(
            total, exit_alive, len(exit_nodes),
            builtin_alive=len(builtin), pool_alive=pool_alive, log=log)
    except Exception as e:
        log("relay zero-alert check failed:", e)
    log(f"relay count: {total} (builtin {builtin}, "
        f"pool {pool_alive}, shoc chains {shoc_chains}), "
        f"min total {MIN_RELAYS}, min pool {MIN_POOL_ALIVE}")
    result = None
    if total < MIN_RELAYS or pool_alive < MIN_POOL_ALIVE:
        result = probe(layout, state, delay_test_all)
        pool = load_pool()
    added = inject_pool(layout)
    if added:
        log(f"injected {added} pool chains into vps YAML")
    return {"count": total, "probe": result, "injected": added}


if __name__ == "__main__":
    import connectivity_watch as watch
    store.init()
    layout = watch.load_layout()
    state = watch.load_state()
    if "--count" not in sys.argv and store.lock_held():
        print("test lock held by watch cycle; retry later")
        sys.exit(2)
    if "--count" in sys.argv:
        total, builtin = count_relays(layout, state)
        print("relay count", total, "builtin", builtin,
              "pool", pool_alive_count(load_pool()))
    elif "--force-probe" in sys.argv:
        with store.TestLock():
            print(probe(layout, state, watch.delay_test_all, force=True))
            print("injected", inject_pool(layout))
    else:
        with store.TestLock():
            print(maybe_run(layout, state, watch.delay_test_all))
