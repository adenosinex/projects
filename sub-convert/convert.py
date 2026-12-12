"""Build the converted Clash YAML for a subscription.

Contents: all parsed main nodes (renamed with a measured download-speed
suffix, e.g. "香港-优化 2.4MB"), a "精选" url-test group with the 3
fastest main nodes by DOWNLOAD speed, a "精选中继" url-test group with
the 3 fastest relay chains by download speed (when an auxiliary
subscription is attached), and an "全部节点" select group.

TEMPLATE CLEANSING (2026-11-13): the VPS subscription is the template.
Every OTHER subscription keeps ONLY its own nodes (parsed, renamed
with the measured speed suffix); the template's rules, dns,
rule-providers, geox-url, mixed-port, allow-lan, mode and log-level
are applied on top. The template sub itself keeps its own doc (it IS
the template), and if the template doc cannot be loaded the converter
falls back to the old behaviour (preserve the sub's own doc / minimal
output) — never crash an existing subscription.

The target's ORIGINAL proxy-groups are kept (node names renamed to
the speed-suffixed names, exactly as the preserve logic already
does). For a link-list source (no groups) the minimal output's
全部节点 select group is the "original" group. The template's
protocol groups (选-AnyTLS etc.), 选-chain and 选-goog are NOT
copied — the rules never reference them.

The template's rules reference exactly 6 group names (AI, 流媒体,
Telegram, 社交, 开发, 节点选择, plus DIRECT/REJECT), which the
target subscriptions do NOT have. So those 6 groups are ADDED when
missing:
- Auto: a url-test over ALL of the target's real nodes, using the
  template's url-test url/interval/tolerance. If the target's
  original groups already contain a url-test group, THAT group's name
  is used as the Auto instead of creating a new one (its members are
  set to all real nodes and its settings to the template's).
- 节点选择 (select): members = [Auto] + [the target's other original
  groups] + [精选] + [精选中继 if chains exist]. For a link-list
  source: members = [Auto, 全部节点, 精选].
- AI, 流媒体, Telegram, 社交, 开发 (select): members = [节点选择].

Speed suffix: download speed in MB/s, one decimal (" 2.4MB"). Nodes
with no measured speed get NO suffix and are never backfilled.
Selection for 精选 / 精选中继 is by download speed_bps, highest first.

Node names are deduplicated first (first occurrence keeps its name,
later duplicates get #2, #3...), then the speed suffix is appended, so
group references always use the renamed names. A chain proxy's
dialer-proxy points at its relay node's RENAMED name in the YAML.
"""
import copy
import json
import os

import yaml

GEN204 = "https://www.gstatic.com/generate_204"

MANUAL_NODES_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "manual_nodes.json")


def _load_manual_nodes(main_yaml_name, main_speed,
                       aux_yaml_name, aux_speed):
    """Manual nodes from data/manual_nodes.json: full mihomo proxy
    dicts appended to every converted YAML under a 家宽 group. An
    entry with "dialer_via": "shoc" gets dialer-proxy set to the
    fastest measured shoc node's YAML name across main+aux (chain:
    client -> shoc -> manual node); an aux relay so chosen is
    force-included (main nodes are always present). Returns
    (proxies, names, needed_aux_relay_yaml_names). A missing or
    invalid file means no manual nodes.
    """
    try:
        with open(MANUAL_NODES_PATH, encoding="utf-8") as f:
            entries = json.load(f)
    except Exception:
        return [], [], set()
    if not isinstance(entries, list):
        return [], [], set()
    shoc_yaml = None
    shoc_is_aux = False
    best = 0.0
    for tname, yname in list(main_yaml_name.items()) + list(aux_yaml_name.items()):
        if "shoc" in tname.lower():
            v = main_speed.get(tname) or aux_speed.get(tname) or 0
            if v > best:
                best, shoc_yaml = v, yname
                shoc_is_aux = tname in aux_yaml_name and tname not in main_yaml_name
    proxies, names, needed = [], [], set()
    for e in entries:
        if not isinstance(e, dict) or not e.get("name"):
            continue
        p = {k: v for k, v in e.items() if k != "dialer_via"}
        if e.get("dialer_via") == "shoc" and shoc_yaml:
            p["dialer-proxy"] = shoc_yaml
            if shoc_is_aux:
                needed.add(shoc_yaml)
        proxies.append(p)
        names.append(str(p["name"]))
    return proxies, names, needed


def _is_info_node(name):
    """Traffic-info pseudo-nodes shipped by subscriptions (name
    carries 已用/剩余 counters); never selectable exits."""
    n = str(name or "")
    return "流量信息" in n or ("已用" in n and "剩余" in n)


OWN_EXTRA_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "own_extra_subs.json")


def _load_own_extra_nodes(main_yaml_name):
    """Own nodes from sibling own subscriptions (data/own_extra_subs.json:
    [{"sub_id": ..., "label": ...}]), merged into the template (vps)
    subscription so all self-owned nodes live in one place. Reads the
    parsed node lists data/subs/<sub_id>.json. Info nodes are dropped;
    name collisions get a ·<label> suffix. Returns
    (proxies, {label: [yaml names]}, [all yaml names]).
    """
    try:
        with open(OWN_EXTRA_PATH, encoding="utf-8") as f:
            conf = json.load(f)
    except Exception:
        return [], {}, []
    if not isinstance(conf, list):
        return [], {}, []
    taken = set(main_yaml_name.values())
    proxies, by_label, all_names = [], {}, []
    base = os.path.dirname(os.path.abspath(__file__))
    for item in conf:
        if not isinstance(item, dict):
            continue
        sid, label = item.get("sub_id"), str(item.get("label") or sid or "")
        if not sid:
            continue
        try:
            with open(os.path.join(base, "data", "subs", sid + ".json"),
                      encoding="utf-8") as f:
                nodes = json.load(f)
        except Exception:
            continue
        if not isinstance(nodes, list):
            continue
        names = []
        for n in nodes:
            if not isinstance(n, dict) or not n.get("name"):
                continue
            if _is_info_node(n.get("name")):
                continue
            p = dict(n)
            nm = str(p["name"])
            if nm in taken:
                nm = nm + "·" + label
                p["name"] = nm
            taken.add(nm)
            proxies.append(p)
            names.append(nm)
            all_names.append(nm)
        if names:
            by_label[label] = names
    return proxies, by_label, all_names


# The VPS subscription whose rules/DNS cleanse every other
# subscription. The template sub itself is exempt (its own doc IS the
# template).
TEMPLATE_SUB_ID = "419387b4d5dc"

# Groups referenced by the template's rules (plus DIRECT/REJECT).
# They are added when the target does not already have them.
RULE_GROUPS = ["AI", "流媒体", "Telegram", "社交", "开发"]

# Google service domains that must never fall through to the CN
# DIRECT rules (2026-12-02): google.cn / services.googleapis.cn were
# explicitly DIRECT, and the other Google .cn domains depended on
# the client's geosite.dat vintage. Explicit suffixes placed before
# GEOSITE,google make the routing independent of geodata, so Google
# login state never rides the real IP. Apple CN domains stay DIRECT
# on purpose (CN iCloud accounts need them).
GOOGLE_PROXY_RULES = [
    "DOMAIN-SUFFIX,googleapis.cn,节点选择",
    "DOMAIN-SUFFIX,gstatic.cn,节点选择",
    "DOMAIN-SUFFIX,google.cn,节点选择",
    "DOMAIN-SUFFIX,google.com.hk,节点选择",
    "DOMAIN-SUFFIX,googleapis.com,节点选择",
    "DOMAIN-SUFFIX,gstatic.com,节点选择",
    "DOMAIN-SUFFIX,google.com,节点选择",
    "DOMAIN-SUFFIX,googleusercontent.com,节点选择",
    "DOMAIN-SUFFIX,googlevideo.com,节点选择",
    "DOMAIN-SUFFIX,ytimg.com,节点选择",
    "DOMAIN-SUFFIX,ggpht.com,节点选择",
    "DOMAIN-SUFFIX,recaptcha.net,节点选择",
    "DOMAIN-SUFFIX,google.dev,节点选择",
    "DOMAIN-SUFFIX,google.net,节点选择",
    "DOMAIN-SUFFIX,g.co,节点选择",
    "DOMAIN-SUFFIX,antigravity.google,节点选择",
    "DOMAIN,google-ohttp-relay-safebrowsing.fastly-edge.com,节点选择",
]


def _fix_google_rules(rules):
    """Route every Google service domain via 节点选择 before any CN
    DIRECT rule can capture it, and move RULE-SET,proxy-domains
    ahead of the CN block. Idempotent."""
    if not isinstance(rules, list):
        return rules
    drop = {"DOMAIN-SUFFIX,services.googleapis.cn,DIRECT",
            "DOMAIN-SUFFIX,google.cn,DIRECT"}
    out = [r for r in rules
           if r not in drop and r not in GOOGLE_PROXY_RULES]
    pd = [r for r in out if isinstance(r, str)
          and r.startswith("RULE-SET,proxy-domains,")]
    out = [r for r in out if r not in pd]

    def idx(pred, default=None):
        for i, r in enumerate(out):
            if isinstance(r, str) and pred(r):
                return i
        return default

    cn_i = idx(lambda r: r.startswith("GEOSITE,cn,"))
    if pd and cn_i is not None:
        out[cn_i:cn_i] = pd
    g_i = idx(lambda r: r.startswith("GEOSITE,google,"))
    if g_i is None:
        g_i = idx(lambda r: r.startswith("GEOSITE,cn,"), len(out))
    out[g_i:g_i] = GOOGLE_PROXY_RULES
    return out



def speed_suffix(speed_bps):
    """' 2.4MB' for a measured download speed, '' when unmeasured."""
    if isinstance(speed_bps, (int, float)) and speed_bps > 0:
        return " %.1fMB" % (speed_bps / 1_000_000)
    return ""


def download_speed(result):
    """Download speed_bps from a per-proxy result dict, or 0."""
    d = (result or {}).get("download") or {}
    sp = d.get("speed_bps")
    return sp if isinstance(sp, (int, float)) and sp > 0 else 0


def delay_ms(result):
    """Delay in ms from a per-proxy result dict, or None."""
    d = (result or {}).get("delay") or {}
    t = d.get("time_s")
    if isinstance(t, (int, float)) and t > 0:
        return int(t * 1000)
    return None


def dedupe_names(nodes):
    seen = {}
    out = []
    for n in nodes:
        p = dict(n)
        name = str(p.get("name", "node"))
        if name in seen:
            seen[name] += 1
            p["name"] = "%s#%d" % (name, seen[name])
        else:
            seen[name] = 1
        out.append(p)
    return out


def pick_top_by_speed(results, count=3):
    """Highest download speed first; only nodes with a measured speed."""
    ok = [r for r in (results or []) if download_speed(r) > 0]
    ok.sort(key=download_speed, reverse=True)
    return ok[:count]


# A relay chain only counts as usable if it actually downloads faster
# than this (user rule, 2026-11-15). Below it, the chain is not
# featured at all — better a short list than a dead one.
CHAIN_MIN_SPEED_BPS = 1_000_000


def _chain_exit_pref(result):
    """Exit-provider preference for a tested chain (IP quality first):
    shoc (fraud 0/100) first, debi (30/100) second, anything else
    last. The chain result carries the exit node name in "exit"."""
    n = str((result or {}).get("exit") or "").lower()
    if "shoc" in n:
        return 0
    if "debi" in n:
        return 1
    return 2


def pick_top_relay_chains(chain_results, count=3):
    """Featured relay chains: only chains at or above
    CHAIN_MIN_SPEED_BPS, shoc-exit chains first (IP quality), then
    debi-exit, then the rest; fastest first within each exit group."""
    usable = [r for r in (chain_results or [])
              if download_speed(r) >= CHAIN_MIN_SPEED_BPS]
    usable.sort(key=lambda r: (_chain_exit_pref(r),
                               -download_speed(r)))
    return usable[:count]


def _rename_dialer_proxy(proxy, main_yaml_name, aux_yaml_name):
    """Return a copy of a proxy with its dialer-proxy renamed to the
    renamed target name (main map first, then aux map, else unchanged).
    A chain proxy whose dialer-proxy still points at the pre-suffix
    name dangles and makes mihomo refuse the whole file."""
    q = dict(proxy)
    dp = q.get("dialer-proxy")
    if isinstance(dp, str):
        q["dialer-proxy"] = main_yaml_name.get(
            dp, aux_yaml_name.get(dp, dp))
    return q


def _rename_source_proxies(source_doc, main_yaml_name):
    """Rename the source doc's own proxies (name + dialer-proxy) to
    the speed-suffixed names. Replicates the dedupe counting so each
    occurrence maps to the right renamed name; a proxy we do not know
    (not in the parsed list) is kept verbatim so no group reference
    ever dangles. Returns the renamed proxy list."""
    seen = {}
    renamed = []
    for p in (source_doc.get("proxies") or []):
        orig = str(p.get("name", ""))
        if orig in seen:
            seen[orig] += 1
            deduped = "%s#%d" % (orig, seen[orig])
        else:
            seen[orig] = 1
            deduped = orig
        q = dict(p)
        if deduped in main_yaml_name:
            q["name"] = main_yaml_name[deduped]
        # A source chain node (dialer-proxy) must point at the
        # RENAMED target: the target node got a speed suffix too, so
        # the original name no longer exists in the YAML and
        # mihomo/FlClash refuses to load it ("dialer-proxy not
        # found").
        dp = q.get("dialer-proxy")
        if isinstance(dp, str) and dp in main_yaml_name:
            q["dialer-proxy"] = main_yaml_name[dp]
        renamed.append(q)
    return renamed


def _rename_group_members(groups, main_yaml_name):
    """Rename node references inside groups to the suffixed names.
    Names not in the map (other group names, DIRECT, REJECT, ...) are
    left untouched. Returns a deep-copied group list."""
    out = []
    for g in (groups or []):
        if not isinstance(g, dict):
            continue
        q = copy.deepcopy(g)
        members = q.get("proxies") or []
        q["proxies"] = [main_yaml_name.get(m, m) for m in members]
        out.append(q)
    return out


def _apply_template(template_doc, source_doc, main_deduped,
                    main_yaml_name, aux_yaml_name, main_renamed,
                    relay_proxies, chain_yaml_proxies, extra_groups,
                    tested_set):
    """Rebuild a subscription's YAML from the VPS template doc.

    The target's own nodes are kept (renamed with speed suffix) and
    its ORIGINAL proxy-groups are kept (node names renamed). The
    template's rules, dns, rule-providers, geox-url, mixed-port,
    allow-lan, mode and log-level replace the target's. The 6 groups
    the template's rules reference (Auto / 节点选择 / AI / 流媒体 /
    Telegram / 社交 / 开发) are added when missing.
    Returns the YAML text.
    """
    # --- the target's original groups + proxies ----------------------
    if (isinstance(source_doc, dict)
            and isinstance(source_doc.get("proxy-groups"), list)):
        doc_proxies = _rename_source_proxies(source_doc, main_yaml_name)
        orig_groups = _rename_group_members(
            source_doc.get("proxy-groups"), main_yaml_name)
    else:
        # Link-list source (no groups): the minimal 全部节点 group is
        # the "original" group.
        doc_proxies = [
            _rename_dialer_proxy(p, main_yaml_name, aux_yaml_name)
            for p in main_renamed
        ]
        orig_groups = [{"name": "全部节点", "type": "select",
                        "proxies": [str(n.get("name", ""))
                                    for n in main_renamed]}]
    doc_proxies = doc_proxies + list(relay_proxies) + list(chain_yaml_proxies)

    # --- Auto: url-test over all real nodes ---------------------------
    # All real (tested) node names, in subscription order.
    auto_members = [main_yaml_name.get(str(n.get("name", "")), "")
                    for n in main_deduped
                    if str(n.get("name", "")) in tested_set]
    # Template's url-test settings (from its Auto group, else defaults).
    t_auto = {}
    for g in (template_doc.get("proxy-groups") or []):
        if isinstance(g, dict) and g.get("name") == "Auto":
            t_auto = g
            break
    auto_url = t_auto.get("url") or GEN204
    auto_interval = t_auto.get("interval") or 300
    auto_tolerance = t_auto.get("tolerance") or 50
    # Reuse an existing url-test group as the Auto; else create "Auto".
    auto_name = None
    for g in orig_groups:
        if g.get("type") == "url-test":
            auto_name = g.get("name")
            g["proxies"] = list(auto_members)
            g["url"] = auto_url
            g["interval"] = auto_interval
            g["tolerance"] = auto_tolerance
            break
    auto_is_original = auto_name is not None
    if not auto_is_original:
        auto_name = "Auto"

    # --- 节点选择 ------------------------------------------------------
    # Members: [Auto] + other original groups + 精选 / 精选中继.
    other_orig = [g.get("name") for g in orig_groups
                  if g.get("name") not in (auto_name, "节点选择")]
    sel_members = [auto_name] + [g["name"] for g in extra_groups] + other_orig
    sel_group = {"name": "节点选择", "type": "select",
                 "proxies": sel_members}

    # --- assemble the group list --------------------------------------
    # Order: 节点选择 first, then Auto (if new), then the original
    # groups in their original order, then the purpose groups, then
    # 精选 / 精选中继.
    groups = [sel_group]
    if not auto_is_original:
        groups.append({"name": "Auto", "type": "url-test",
                       "url": auto_url, "interval": auto_interval,
                       "tolerance": auto_tolerance,
                       "proxies": list(auto_members)})
    groups.extend([g for g in orig_groups if g.get("name") != "节点选择"])
    existing = {g.get("name") for g in groups}
    for pname in RULE_GROUPS:
        if pname not in existing:
            groups.append({"name": pname, "type": "select",
                           "proxies": ["节点选择"]})
            existing.add(pname)
    groups.extend(extra_groups)

    # --- assemble: template's top-level keys verbatim -----------------
    # Keep the template's key order; only proxies / proxy-groups are
    # replaced with the target's rebuilt ones.
    doc = {}
    for k, v in template_doc.items():
        if k == "proxies":
            doc[k] = doc_proxies
        elif k == "proxy-groups":
            doc[k] = groups
        else:
            doc[k] = copy.deepcopy(v)
    doc.setdefault("proxies", doc_proxies)
    doc.setdefault("proxy-groups", groups)

    # Safety net: every group the rules reference must exist. The 6
    # rule groups are added above, so this should never trigger; if
    # it does, add the missing group with [节点选择] members.
    group_names = {g.get("name") for g in groups}
    for rule in (doc.get("rules") or []):
        if not isinstance(rule, str):
            continue
        parts = rule.split(",")
        if len(parts) >= 3:
            policy = parts[2]
        elif len(parts) >= 2:
            policy = parts[1]
        else:
            continue
        if (policy and policy not in ("DIRECT", "REJECT")
                and policy not in group_names):
            groups.append({"name": policy, "type": "select",
                           "proxies": ["节点选择"]})
            group_names.add(policy)

    # --- break proxy-group cycles (2026-11-17, planb) -----------------
    # A source subscription may ship service groups that list 节点选择
    # as a fallback member (planb's ChatGPT/Telegram/... do). Those
    # groups are also members of 节点选择, so the back-reference creates
    # a 节点选择 -> group -> 节点选择 cycle that Clash rejects
    # ("Loop is detected in ProxyGroup"). Strip 节点选择 from the
    # members of any group that 节点选择 itself contains; the group
    # stays reachable inside 节点选择 and falls through to its nodes.
    # Groups added by the template (RULE_GROUPS / safety net) are not
    # members of 节点选择, so they keep their 节点选择 fallback.
    sel_set = set(sel_members)
    for g in groups:
        if g.get("name") in sel_set and g.get("name") != "节点选择":
            proxies = g.get("proxies") or []
            if "节点选择" in proxies:
                g["proxies"] = [p for p in proxies if p != "节点选择"]

    doc["rules"] = _fix_google_rules(doc.get("rules"))
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)


def build_yaml(main_nodes, aux_nodes, direct_results, chain_results,
               chain_proxies, source_doc=None, template_doc=None,
               sub_id=None, featured_override=None):
    """Returns (yaml_text, featured_rows, relay_featured_rows).

    main_nodes / aux_nodes: parsed node dicts (aux may be []). Pass the
    FULL parsed lists (including info nodes) — only the node NAMES are
    renamed; untested nodes keep their original name (no suffix).
    direct_results: Phase-1 per-proxy results, each with name/role.
    chain_results: Phase-2 per-proxy results (kind=chain).
    chain_proxies: chain proxy dicts as built for the test (name
        "<relay>-><exit>", dialer-proxy "<relay>").
    source_doc: the source subscription's parsed YAML dict (or None).
        When it has proxy-groups, the output keeps the source's whole
        structure (groups, rules, dns, ...) verbatim, renames node
        references to the suffixed names, and appends 精选 / 精选中继.
    template_doc: the VPS template's parsed YAML dict (or None). For
        every subscription except the template sub itself, the output
        is rebuilt from the template (only the sub's own nodes and its
        original groups are kept; rules/dns/etc. come from the
        template). If the template cannot be loaded, falls back to the
        source_doc behaviour below.
    sub_id: the subscription being built, to exempt the template sub
        itself from template cleansing.
    featured_override: optional list of (deduped) test names to use as
        the 精选, in order, instead of the top 3 by download speed.
        Used by the featured-node watchdog (featured_watch.py) when
        all published 精选 nodes are bad: it rebuilds the YAML with
        replacement nodes while keeping everything else (groups,
        rules, dns, 精选中继) exactly as a normal rebuild would.
        Names not found in the direct results are skipped.
    """
    aux_nodes = aux_nodes or []
    chain_results = [r for r in (chain_results or []) if r is not None]
    chain_proxies = chain_proxies or []
    direct_results = [r for r in (direct_results or []) if r is not None]

    # --- speeds by test proxy name ------------------------------------
    main_speed = {}
    aux_speed = {}
    for r in (direct_results or []):
        sp = download_speed(r)
        if r.get("role") == "main":
            main_speed[r["name"]] = sp
        elif r.get("role") == "aux":
            aux_speed[r["name"]] = sp

    # --- rename main + aux nodes with speed suffix --------------------
    main_deduped = dedupe_names(main_nodes)
    main_renamed = []
    main_yaml_name = {}   # test name -> YAML name
    for n in main_deduped:
        base = str(n.get("name", ""))
        p = dict(n)
        p["name"] = base + speed_suffix(main_speed.get(base))
        main_renamed.append(p)
        main_yaml_name[base] = p["name"]
    aux_renamed = []
    aux_yaml_name = {}    # test name -> YAML name
    for n in dedupe_names(aux_nodes):
        base = str(n.get("name", ""))
        p = dict(n)
        p["name"] = base + speed_suffix(aux_speed.get(base))
        aux_renamed.append(p)
        aux_yaml_name[base] = p["name"]
    # A dialer-proxy inside an aux node must point at the RENAMED
    # target (same rule as for main nodes below).
    for p in aux_renamed:
        dp = p.get("dialer-proxy")
        if isinstance(dp, str) and dp in aux_yaml_name:
            p["dialer-proxy"] = aux_yaml_name[dp]

    # --- 精选: top 3 main by download speed ---------------------------
    # featured_override (watchdog): use the given test names, in
    # order, instead of the top 3 by speed. Names not found in the
    # direct results are skipped.
    if featured_override is not None:
        _by_name = {r["name"]: r for r in (direct_results or [])
                    if r.get("role") == "main"}
        featured = [_by_name[nm] for nm in featured_override
                    if nm in _by_name]
    else:
        featured = pick_top_by_speed(
            [r for r in (direct_results or []) if r.get("role") == "main"],
            3)
    featured_names = [main_yaml_name.get(r["name"], r["name"])
                      for r in featured]
    featured_rows = [{
        "name": main_yaml_name.get(r["name"], r["name"]),
        "delay_ms": delay_ms(r),
        "speed_bps": download_speed(r),
        "speed_mb": round(download_speed(r) / 1_000_000, 1),
    } for r in featured]

    # --- 精选中继: usable chains only (>= 1 MB/s), shoc-exit first ---
    relay_featured = pick_top_relay_chains(chain_results, 3)
    chain_yaml_proxies = []
    chain_yaml_names = []
    relay_featured_rows = []
    needed_relays = set()   # relay YAML names used by featured chains
    chain_by_name = {p["name"]: p for p in chain_proxies}
    for r in relay_featured:
        p = chain_by_name.get(r["name"])
        if p is None:
            continue
        cp = dict(p)
        cp["name"] = p["name"] + speed_suffix(download_speed(r))
        # The relay is an aux node; fall back to the main map so a
        # chain whose relay is a main node still resolves.
        relay_yname = aux_yaml_name.get(
            p.get("dialer-proxy", ""),
            main_yaml_name.get(p.get("dialer-proxy", ""),
                               p.get("dialer-proxy", "")))
        cp["dialer-proxy"] = relay_yname
        chain_yaml_proxies.append(cp)
        chain_yaml_names.append(cp["name"])
        needed_relays.add(relay_yname)
        relay_featured_rows.append({
            "name": cp["name"],
            "relay": r.get("relay", ""),
            "exit": r.get("exit", ""),
            "delay_ms": delay_ms(r),
            "speed_bps": download_speed(r),
            "speed_mb": round(download_speed(r) / 1_000_000, 1),
        })

    # relay nodes actually used by the featured chains
    relay_proxies = [p for p in aux_renamed
                     if p["name"] in needed_relays]

    # --- manual nodes (e.g. UR residential exit, 2026-12-07) ---------
    # Appended via relay_proxies so all three output paths include
    # them; the 家宽 group joins extra_groups below.
    manual_proxies, manual_names, manual_relays = [], [], set()
    if sub_id in _manual_sub_ids():
        manual_proxies, manual_names, manual_relays = _load_manual_nodes(
            main_yaml_name, main_speed, aux_yaml_name, aux_speed)
    if manual_proxies:
        have = {p["name"] for p in relay_proxies}
        relay_proxies += [p for p in aux_renamed
                          if p["name"] in manual_relays
                          and p["name"] not in have]
        relay_proxies += manual_proxies

    # --- own extra nodes merged into the vps hub (2026-12-07) --------
    own_extra_groups = {}
    own_extra_names = []
    if sub_id == TEMPLATE_SUB_ID:
        own_proxies, own_extra_groups, own_extra_names = \
            _load_own_extra_nodes(main_yaml_name)
        relay_proxies += own_proxies

    # --- assemble -------------------------------------------------------
    # The 精选 / 精选中继 groups to append (same in both paths).
    extra_groups = []
    if featured_names:
        extra_groups.append({"name": "精选", "type": "url-test",
                             "url": GEN204, "interval": 300, "tolerance": 50,
                             "proxies": featured_names})
    if chain_yaml_names:
        extra_groups.append({"name": "精选中继", "type": "url-test",
                             "url": GEN204, "interval": 300, "tolerance": 50,
                             "proxies": chain_yaml_names})
    if manual_names:
        extra_groups.append({"name": "家宽", "type": "url-test",
                             "url": GEN204, "interval": 300, "tolerance": 50,
                             "proxies": manual_names})

    # Template cleansing: every subscription except the template sub
    # itself is rebuilt from the VPS template (only its own nodes and
    # its original groups are kept; rules/dns/etc. come from the
    # template). If the template doc is missing/unusable, fall through
    # to the old behaviour below.
    if (sub_id != TEMPLATE_SUB_ID
            and isinstance(template_doc, dict)
            and isinstance(template_doc.get("proxy-groups"), list)):
        tested_set = {r["name"] for r in direct_results
                      if r.get("role") == "main"}
        text = _apply_template(
            template_doc, source_doc, main_deduped, main_yaml_name,
            aux_yaml_name, main_renamed, relay_proxies,
            chain_yaml_proxies, extra_groups, tested_set)
        return text, featured_rows, relay_featured_rows

    if (isinstance(source_doc, dict)
            and isinstance(source_doc.get("proxy-groups"), list)):
        # Preserve the source subscription's whole structure verbatim:
        # only node names change (speed suffix), references in the
        # original groups are renamed to match, then 精选 / 精选中继 are
        # appended. All other sections (rules, dns, ...) stay as-is.
        doc = copy.deepcopy(source_doc)
        renamed_proxies = _rename_source_proxies(doc, main_yaml_name)
        doc["proxies"] = (renamed_proxies + relay_proxies
                          + chain_yaml_proxies)
        # Rename member references inside the ORIGINAL groups only.
        # Names not in the map (other group names, DIRECT, REJECT, ...)
        # are left untouched.
        for g in doc["proxy-groups"]:
            members = g.get("proxies") or []
            g["proxies"] = [main_yaml_name.get(m, m) for m in members]
        if sub_id == TEMPLATE_SUB_ID:
            # Own-nodes hub cleanup (2026-12-07): the source 节点选择
            # listed every node bare (39 members incl. info nodes).
            # Rebuild a clean hierarchy: 节点选择 holds only groups;
            # own nodes are centralised under 自有节点 (shoc / debi /
            # merged own subs / protocol groups / 全部自有); info
            # nodes move to a trailing 信息 group.
            tested_set = {r["name"] for r in direct_results
                          if r.get("role") == "main"}
            real_yaml = [main_yaml_name[str(n.get("name", ""))]
                         for n in main_deduped
                         if not _is_info_node(n.get("name"))]
            info_yaml = [main_yaml_name[str(n.get("name", ""))]
                         for n in main_deduped
                         if _is_info_node(n.get("name"))]
            auto_members = [main_yaml_name[str(n.get("name", ""))]
                            for n in main_deduped
                            if str(n.get("name", "")) in tested_set
                            and not _is_info_node(n.get("name"))]
            proto_groups = [g for g in doc["proxy-groups"]
                            if str(g.get("name", "")).startswith("选-")]
            for g in proto_groups:
                g["proxies"] = [m for m in (g.get("proxies") or [])
                                if m in real_yaml]
            proto_groups = [g for g in proto_groups if g.get("proxies")]
            own_groups = []
            for pref in ("shoc", "debi"):
                members = [m for m in real_yaml
                           if m.lower().startswith(pref)]
                if members:
                    own_groups.append({"name": pref, "type": "url-test",
                                       "url": GEN204, "interval": 300,
                                       "tolerance": 50, "proxies": members})
            for label, names in own_extra_groups.items():
                own_groups.append({"name": label, "type": "select",
                                   "proxies": list(names)})
            all_own = real_yaml + own_extra_names
            own_groups.append({"name": "全部自有", "type": "select",
                               "proxies": all_own})
            own_members = ([g["name"] for g in own_groups
                            if g["name"] != "全部自有"]
                           + [g["name"] for g in proto_groups]
                           + ["全部自有"])
            extra_names = [g["name"] for g in extra_groups]
            groups = [{"name": "节点选择", "type": "select",
                       "proxies": ["Auto"] + extra_names + ["自有节点"]},
                      {"name": "Auto", "type": "url-test", "url": GEN204,
                       "interval": 300, "tolerance": 50,
                       "proxies": auto_members}]
            groups += extra_groups
            groups.append({"name": "自有节点", "type": "select",
                           "proxies": own_members})
            groups += own_groups + proto_groups
            existing = {g["name"] for g in groups}
            for pname in RULE_GROUPS:
                if pname not in existing:
                    groups.append({"name": pname, "type": "select",
                                   "proxies": ["节点选择"]})
                    existing.add(pname)
            if info_yaml:
                groups.append({"name": "信息", "type": "select",
                               "proxies": info_yaml})
            # Safety net: groups referenced by rules must exist.
            gnames = {g["name"] for g in groups}
            for rule in (doc.get("rules") or []):
                if not isinstance(rule, str):
                    continue
                parts = rule.split(",")
                policy = parts[2] if len(parts) >= 3 else (
                    parts[1] if len(parts) >= 2 else None)
                if (policy and policy not in ("DIRECT", "REJECT")
                        and policy not in gnames):
                    groups.append({"name": policy, "type": "select",
                                   "proxies": ["节点选择"]})
                    gnames.add(policy)
            doc["proxy-groups"] = groups
        else:
            doc["proxy-groups"] = list(doc["proxy-groups"]) + extra_groups
            if manual_names:
                for g in doc["proxy-groups"]:
                    if g.get("name") == "节点选择":
                        m = g.get("proxies") or []
                        if "家宽" not in m:
                            g["proxies"] = m + ["家宽"]
                        break
        if any(g.get("name") == "节点选择" for g in doc["proxy-groups"]):
            doc["rules"] = _fix_google_rules(doc.get("rules"))
        text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
        return text, featured_rows, relay_featured_rows

    # Fallback (bare link list / no groups in source): minimal output.
    doc_proxies = list(main_renamed) + relay_proxies + chain_yaml_proxies
    groups = list(extra_groups)
    groups.append({"name": "全部节点", "type": "select",
                   "proxies": [str(n.get("name", "")) for n in main_renamed]
                   + manual_names})

    doc = {"proxies": doc_proxies, "proxy-groups": groups}
    text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    return text, featured_rows, relay_featured_rows


# ---------------------------------------------------------------------------
# Simple subscriptions (2026-12-08 restructure): shoc / debi / own-nodes.
# Flat structure: 节点选择 -> [Auto, 精选, 精选中继?, 家宽?]; dead nodes
# (not in alive_names) are pruned from proxies and groups.
# ---------------------------------------------------------------------------

LAYOUT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "sub_layout.json")


def _layout():
    try:
        with open(LAYOUT_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _manual_sub_ids():
    return set(_layout().get("manual_subs") or [])


def build_simple_yaml(main_nodes, aux_nodes, direct_results, chain_results,
                      chain_proxies, template_doc=None, alive_names=None,
                      manual=False, dialer_proxy=None):
    """Returns (yaml_text, featured_rows, relay_featured_rows).

    alive_names: set of main test-names currently connectable; nodes not
    in the set are pruned. None = keep all.
    manual: include manual nodes (UR residential) under a 家宽 group.
    dialer_proxy: full proxy dict (already renamed) used as dialer-proxy
    target for manual nodes with dialer_via=shoc; included in proxies.
    """
    aux_nodes = aux_nodes or []
    chain_results = [r for r in (chain_results or []) if r is not None]
    chain_proxies = chain_proxies or []
    direct_results = [r for r in (direct_results or []) if r is not None]
    alive = set(alive_names) if alive_names is not None else None

    def is_alive(base):
        return alive is None or base in alive

    main_speed = {}
    aux_speed = {}
    for r in direct_results:
        if r.get("role") == "main":
            main_speed[r["name"]] = download_speed(r)
        elif r.get("role") == "aux":
            aux_speed[r["name"]] = download_speed(r)

    main_renamed = []
    main_yaml_name = {}
    for n in dedupe_names(main_nodes):
        base = str(n.get("name", ""))
        if _is_info_node(base) or not is_alive(base):
            continue
        p = dict(n)
        p["name"] = base + speed_suffix(main_speed.get(base))
        main_renamed.append(p)
        main_yaml_name[base] = p["name"]

    aux_yaml_name = {}
    aux_renamed_by_base = {}
    for n in dedupe_names(aux_nodes):
        base = str(n.get("name", ""))
        p = dict(n)
        p["name"] = base + speed_suffix(aux_speed.get(base))
        aux_yaml_name[base] = p["name"]
        aux_renamed_by_base[base] = p

    featured = pick_top_by_speed(
        [r for r in direct_results
         if r.get("role") == "main" and is_alive(r["name"])], 3)
    featured_names = [main_yaml_name[r["name"]] for r in featured
                      if r["name"] in main_yaml_name]
    featured_rows = [{
        "name": main_yaml_name.get(r["name"], r["name"]),
        "delay_ms": delay_ms(r),
        "speed_bps": download_speed(r),
        "speed_mb": round(download_speed(r) / 1_000_000, 1),
    } for r in featured if r["name"] in main_yaml_name]

    relay_pool = [r for r in chain_results
                  if is_alive(r.get("exit", ""))]
    relay_featured = pick_top_relay_chains(relay_pool, 3)
    chain_by_name = {p["name"]: p for p in chain_proxies}
    chain_yaml_proxies = []
    chain_yaml_names = []
    relay_featured_rows = []
    needed_relays = set()
    for r in relay_featured:
        p = chain_by_name.get(r["name"])
        if p is None:
            continue
        cp = dict(p)
        cp["name"] = p["name"] + speed_suffix(download_speed(r))
        relay_yname = aux_yaml_name.get(
            p.get("dialer-proxy", ""),
            main_yaml_name.get(p.get("dialer-proxy", ""),
                               p.get("dialer-proxy", "")))
        cp["dialer-proxy"] = relay_yname
        chain_yaml_proxies.append(cp)
        chain_yaml_names.append(cp["name"])
        needed_relays.add(relay_yname)
        relay_featured_rows.append({
            "name": cp["name"],
            "relay": r.get("relay", ""),
            "exit": r.get("exit", ""),
            "delay_ms": delay_ms(r),
            "speed_bps": download_speed(r),
            "speed_mb": round(download_speed(r) / 1_000_000, 1),
        })
    relay_proxies = [aux_renamed_by_base[b] for b in aux_renamed_by_base
                     if aux_yaml_name[b] in needed_relays]

    manual_proxies = []
    manual_names = []
    if manual and dialer_proxy is None:
        # merged own-nodes sub: dialer is the fastest alive shoc node
        # already inside this YAML (single-node rule)
        best_base, best_sp = None, -1.0
        for base, yname in main_yaml_name.items():
            if "shoc" in base.lower():
                sp = main_speed.get(base) or 0
                if sp > best_sp:
                    best_base, best_sp = base, sp
        if best_base is not None:
            dialer_proxy = {"name": main_yaml_name[best_base],
                            "_in_main": True}
    if manual:
        try:
            with open(MANUAL_NODES_PATH, encoding="utf-8") as f:
                entries = json.load(f)
        except Exception:
            entries = []
        for e in entries if isinstance(entries, list) else []:
            if not isinstance(e, dict) or not e.get("name"):
                continue
            p = {k: v for k, v in e.items() if k != "dialer_via"}
            if e.get("dialer_via") == "shoc" and dialer_proxy:
                p["dialer-proxy"] = dialer_proxy["name"]
            manual_proxies.append(p)
            manual_names.append(str(p["name"]))

    # FLAT output (user 2026-12-08: 不要分组，就一个列表): one sorted
    # proxy list, one select group, rule policies remapped to it.
    speed_by_yaml = {}
    for base, yname in main_yaml_name.items():
        speed_by_yaml[yname] = main_speed.get(base) or 0
    chain_speed_by_yaml = {}
    for r in relay_featured:
        chain_speed_by_yaml[r["name"] + speed_suffix(
            download_speed(r))] = download_speed(r)
    ranked = sorted(
        list(main_renamed) + list(chain_yaml_proxies),
        key=lambda p: -(speed_by_yaml.get(p["name"])
                        or chain_speed_by_yaml.get(p["name"]) or 0))
    proxies = ranked + list(manual_proxies)
    if dialer_proxy and manual_names and not dialer_proxy.get("_in_main"):
        proxies.append(dialer_proxy)
    proxies += relay_proxies

    if isinstance(template_doc, dict) and template_doc:
        doc = copy.deepcopy(template_doc)
    else:
        doc = {}
    doc["proxies"] = proxies
    doc["proxy-groups"] = [{
        "name": "节点选择", "type": "select",
        "proxies": [p["name"] for p in proxies] + ["DIRECT"],
    }]
    if doc.get("rules"):
        fixed = _fix_google_rules(doc["rules"])
        remapped = []
        for rule in fixed:
            if not isinstance(rule, str):
                remapped.append(rule)
                continue
            parts = rule.split(",")
            if len(parts) >= 3:
                if parts[2] not in ("DIRECT", "REJECT"):
                    parts[2] = "节点选择"
            elif len(parts) == 2 and parts[0] == "MATCH":
                parts[1] = "节点选择"
            remapped.append(",".join(parts))
        doc["rules"] = remapped
    text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False,
                          width=10 ** 9)
    return text, featured_rows, relay_featured_rows
