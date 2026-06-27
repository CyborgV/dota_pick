#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dota 2 选英雄助手 · Stratz 版 (含中文别名匹配)
数据: Stratz GraphQL。克制(大样本高分段) + 协同(己方配合) + 真实1-5号位。
token: 环境变量 STRATZ_TOKEN 或同目录 .env 文件 (STRATZ_TOKEN=eyJ...)。
依赖: numpy。别名表来自同目录 aliases.py。
运行:
  python dota_pick_stratz.py
  python dota_pick_stratz.py --refresh
  python dota_pick_stratz.py --bracket DIVINE_IMMORTAL
  python dota_pick_stratz.py --explain 人马 小鱼
  python dota_pick_stratz.py --diagnose
"""
import os, sys, time, json, argparse, urllib.request, urllib.error, re
import numpy as np

try:
    from aliases import HERO_ALIASES
except ImportError:
    HERO_ALIASES = {}

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "stratz_cache.npz")
META = os.path.join(HERE, "stratz_meta.json")
PARTIAL = os.path.join(HERE, "stratz_partial.json")
ENDPOINT = "https://api.stratz.com/graphql"
CACHE_TTL_H = 24
DEFAULT_K = 50
BRACKET_BASIC = "DIVINE_IMMORTAL"
WINWEEK_BRACKETS = ["DIVINE", "IMMORTAL"]
POSITIONS = ["POSITION_1", "POSITION_2", "POSITION_3", "POSITION_4", "POSITION_5"]
POS_NAME = {1: "安全路核心", 2: "中单", 3: "劣势路", 4: "游走辅助", 5: "硬辅"}
LANE_SHARE_MIN = 0.12
POS_TO_LANE_IDX = {1: 0, 2: 1, 3: 2}


def load_token():
    t = os.environ.get("STRATZ_TOKEN")
    if t:
        return t.strip()
    env = os.path.join(HERE, ".env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.strip().startswith("STRATZ_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def gql(token, query, variables=None, retries=4):
    body = {"query": query}
    if variables:
        body["variables"] = variables
    payload = json.dumps(body).encode()
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(
            ENDPOINT, data=payload,
            headers={"Authorization": "Bearer " + token,
                     "Content-Type": "application/json",
                     "User-Agent": "STRATZ_API"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                d = json.load(r)
            if "errors" in d:
                raise RuntimeError("GraphQL errors: " + json.dumps(d["errors"], ensure_ascii=False)[:300])
            return d["data"]
        except urllib.error.HTTPError as e:
            code = e.code
            msg = e.read().decode("utf-8", "ignore")[:200]
            last = "HTTP " + str(code) + ": " + msg
            if code == 429:
                wait = 2 ** attempt + 2
                print("      ! 限流, 等" + str(wait) + "s")
                time.sleep(wait)
                continue
            time.sleep(2 ** attempt)
        except Exception as e:
            last = type(e).__name__ + ": " + str(e)[:200]
            time.sleep(2 ** attempt)
    raise RuntimeError("请求失败: " + str(last))


def build_table(bracket_basic=BRACKET_BASIC):
    token = load_token()
    if not token:
        sys.exit("未找到 Stratz token, 设 STRATZ_TOKEN 环境变量或建 .env 文件。")

    print("正在从 Stratz 拉取数据建表 ...")
    print("(分段 " + bracket_basic + "; 免费层250/分钟, 约一分钟; 支持断点续传)\n")

    print("  [1/3] 英雄列表 ...")
    d = gql(token, "query { constants { heroes { id displayName roles { roleId } } } }")
    heroes = d["constants"]["heroes"]
    heroes.sort(key=lambda h: h["id"])
    ids = [h["id"] for h in heroes]
    names = [h["displayName"] for h in heroes]
    roles = [[r["roleId"] for r in (h.get("roles") or [])] for h in heroes]
    id2idx = {h: i for i, h in enumerate(ids)}
    n = len(ids)
    if str(bracket_basic).lower() in ("pro", "0"):
        pass
    base_w = np.full(n, 0.5)
    is_support = np.array(["SUPPORT" in r for r in roles])
    print("        " + str(n) + " 个英雄, 辅助标记 " + str(int(is_support.sum())) + " 个")

    print("  [2/3] 各英雄 5 个位置的胜率/场次 (5 次批量查询) ...")
    pos_games = np.zeros((n, 5))
    pos_wins = np.zeros((n, 5))
    q_pos = """
    query($heroes:[Short!],$pos:[MatchPlayerPositionType!],$br:[RankBracket!]){
      heroStats { winWeek(heroIds:$heroes, positionIds:$pos, bracketIds:$br, take:200){
        heroId matchCount winCount } } }
    """
    for li, pos in enumerate(POSITIONS):
        d = gql(token, q_pos, {"heroes": ids, "pos": [pos], "br": WINWEEK_BRACKETS})
        rows = d["heroStats"]["winWeek"] or []
        for r in rows:
            i = id2idx.get(r["heroId"])
            if i is None:
                continue
            pos_games[i][li] += r["matchCount"]
            pos_wins[i][li] += r["winCount"]
        print("        " + pos + ": " + str(len(rows)) + " 行")
        time.sleep(0.3)
    pos_total = pos_games.sum(1, keepdims=True)
    pos_share = pos_games / np.maximum(pos_total, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        pos_wr = np.where(pos_games > 0, pos_wins / pos_games, -1.0)
    base_w = np.where(pos_total.ravel() > 0, pos_wins.sum(1) / np.maximum(pos_total.ravel(), 1), 0.5)

    print("  [3/3] " + str(n) + " 个英雄的克制+协同 (matchUp) ...")
    done = {}
    if os.path.exists(PARTIAL):
        try:
            done = json.load(open(PARTIAL, encoding="utf-8"))
            print("        断点续传: 已完成 " + str(len(done)))
        except Exception:
            done = {}
    q_mu = """
    query($h:Short,$br:[RankBracketBasicEnum!]){
      heroStats { matchUp(heroId:$h, bracketBasicIds:$br, take:200){
        vs   { heroId2 winCount matchCount }
        with { heroId2 winCount matchCount } } } }
    """
    for h in ids:
        if str(h) in done:
            continue
        d = gql(token, q_mu, {"h": h, "br": [bracket_basic]})
        mu = d["heroStats"]["matchUp"]
        done[str(h)] = mu[0] if mu else {"vs": [], "with": []}
        json.dump(done, open(PARTIAL, "w", encoding="utf-8"))
        if len(done) % 10 == 0 or len(done) == n:
            print("        [" + str(len(done)) + "/" + str(n) + "]")
        time.sleep(0.25)

    adv_raw = np.zeros((n, n))
    games_vs = np.zeros((n, n))
    syn_raw = np.zeros((n, n))
    games_with = np.zeros((n, n))
    for hid_str, mu in done.items():
        i = id2idx.get(int(hid_str))
        if i is None:
            continue
        for v in (mu.get("vs") or []):
            j = id2idx.get(v["heroId2"])
            if j is None or v["matchCount"] == 0:
                continue
            adv_raw[i][j] = v["winCount"] / v["matchCount"] - base_w[i]
            games_vs[i][j] = v["matchCount"]
        for w in (mu.get("with") or []):
            j = id2idx.get(w["heroId2"])
            if j is None or w["matchCount"] == 0:
                continue
            syn_raw[i][j] = w["winCount"] / w["matchCount"] - base_w[i]
            games_with[i][j] = w["matchCount"]
    np.fill_diagonal(adv_raw, 0)
    np.fill_diagonal(syn_raw, 0)

    np.savez_compressed(
        CACHE,
        adv_raw=adv_raw.astype(np.float32), games_vs=games_vs.astype(np.float32),
        syn_raw=syn_raw.astype(np.float32), games_with=games_with.astype(np.float32),
        base_w=base_w.astype(np.float32),
        pos_share=pos_share.astype(np.float32), pos_wr=pos_wr.astype(np.float32),
        is_support=is_support, ids=np.array(ids))
    json.dump({"names": names, "roles": roles, "built_at": time.time(), "bracket": bracket_basic},
              open(META, "w", encoding="utf-8"), ensure_ascii=False)
    if os.path.exists(PARTIAL):
        os.remove(PARTIAL)
    print("\n建表完成 -> " + CACHE)
    print("自检: 克制覆盖 " + str(round(100 * np.mean(games_vs > 0))) + "%, 协同覆盖 " +
          str(round(100 * np.mean(games_with > 0))) + "%, 位置 " +
          str(round(100 * np.mean(pos_share.sum(1) > 0))) + "%")
    print("克制样本中位 " + str(int(np.median(games_vs[games_vs > 0]))) + " 场\n")


def cache_fresh():
    if not (os.path.exists(CACHE) and os.path.exists(META)):
        return False
    try:
        m = json.load(open(META, encoding="utf-8"))
        return (time.time() - m.get("built_at", 0)) / 3600 < CACHE_TTL_H
    except Exception:
        return False


class AmbiguousHero(Exception):
    def __init__(self, query, idxs, names):
        self.query = query
        self.idxs = idxs
        self.options = [names[i] for i in idxs]
        super().__init__(query + " 匹配到多个: " + ", ".join(self.options))


class Advisor:
    def __init__(self, shrink_k=DEFAULT_K, base_weight=0.4, synergy_weight=1.0):
        d = np.load(CACHE, allow_pickle=True)
        self.adv_raw = d["adv_raw"].astype(np.float64)
        self.games_vs = d["games_vs"].astype(np.float64)
        self.syn_raw = d["syn_raw"].astype(np.float64)
        self.games_with = d["games_with"].astype(np.float64)
        self.base = d["base_w"].astype(np.float64)
        self.pos_share = d["pos_share"].astype(np.float64)
        self.pos_wr = d["pos_wr"].astype(np.float64)
        self.is_support = d["is_support"]
        m = json.load(open(META, encoding="utf-8"))
        self.names = m["names"]
        self.roles = m["roles"]
        self.bracket = m.get("bracket", "?")
        self.built_at = m.get("built_at", 0)
        self.n = len(self.names)
        self.K = shrink_k
        self.wb = base_weight
        self.wsyn = synergy_weight
        self.rel_vs = self.games_vs / (self.games_vs + self.K)
        self.rel_with = self.games_with / (self.games_with + self.K)
        self._build_alias_index()

    def _build_alias_index(self):
        self._norm = lambda s: re.sub(r"[\s\-'_]", "", s.strip().lower())
        disp2idx = {nm: i for i, nm in enumerate(self.names)}
        self._alias2idx = {}
        for disp, al in HERO_ALIASES.items():
            idx = disp2idx.get(disp)
            if idx is None:
                continue
            for key in set(al) | {disp}:
                nk = self._norm(key)
                if not nk:
                    continue
                self._alias2idx.setdefault(nk, [])
                if idx not in self._alias2idx[nk]:
                    self._alias2idx[nk].append(idx)
        self._norm_names = [(self._norm(nm), i) for i, nm in enumerate(self.names)]

    def resolve(self, s):
        raw = s.strip()
        if not raw:
            return None
        nk = self._norm(raw)
        if not nk:
            return None
        if nk in self._alias2idx:
            hits = self._alias2idx[nk]
            if len(hits) == 1:
                return hits[0]
            raise AmbiguousHero(raw, hits, self.names)
        exact = [i for n, i in self._norm_names if n == nk]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise AmbiguousHero(raw, exact, self.names)
        sub = [i for n, i in self._norm_names if nk in n]
        for ak, idxs in self._alias2idx.items():
            if nk in ak:
                for i in idxs:
                    if i not in sub:
                        sub.append(i)
        if len(sub) == 1:
            return sub[0]
        if len(sub) > 1:
            raise AmbiguousHero(raw, sub, self.names)
        import difflib
        cand = difflib.get_close_matches(nk, [n for n, _ in self._norm_names], n=3, cutoff=0.78)
        if cand:
            idxs = []
            for c in cand:
                for n, i in self._norm_names:
                    if n == c and i not in idxs:
                        idxs.append(i)
            if len(idxs) == 1:
                return idxs[0]
            if len(idxs) > 1:
                raise AmbiguousHero(raw, idxs, self.names)
        raise KeyError("找不到英雄: " + s)

    def parse_list(self, raw):
        out = []
        for tok in raw.replace("，", ",").split(","):
            if not tok.strip():
                continue
            i = self.resolve(tok)
            if i is not None:
                out.append(i)
        return out

    def can_play(self, idx, pos):
        if pos in (4, 5):
            return bool(self.is_support[idx])
        if pos in (1, 2, 3):
            return self.pos_share[idx][POS_TO_LANE_IDX[pos]] >= LANE_SHARE_MIN
        return True

    def pos_winrate(self, idx, pos):
        if pos in (1, 2, 3):
            wr = self.pos_wr[idx][POS_TO_LANE_IDX[pos]]
            return wr if wr >= 0 else self.base[idx]
        vals = [self.pos_wr[idx][k] for k in (0, 2) if self.pos_wr[idx][k] >= 0]
        return float(np.mean(vals)) if vals else self.base[idx]

    def recommend(self, e_idx, a_idx, pos=None, top=12):
        taken = set(e_idx) | set(a_idx)
        counter = (self.adv_raw[:, e_idx] * self.rel_vs[:, e_idx]).sum(1) if e_idx else np.zeros(self.n)
        synergy = (self.syn_raw[:, a_idx] * self.rel_with[:, a_idx]).sum(1) if a_idx else np.zeros(self.n)
        if pos:
            pw = np.array([self.pos_winrate(i, pos) for i in range(self.n)])
        else:
            pw = self.base.copy()
        score = self.wb * (pw - pw.mean()) + counter + self.wsyn * synergy
        order = np.argsort(-score)
        res, fb = [], []
        for c in order:
            if c in taken:
                continue
            row = (self.names[c], float(score[c]), float(pw[c]), float(counter[c]), float(synergy[c]))
            if pos and not self.can_play(c, pos):
                fb.append(row)
                continue
            res.append(row)
            if len(res) >= top:
                break
        if len(res) < top:
            for row in fb[:top - len(res)]:
                res.append(row + ("(位置不典型)",))
        return res

    def explain(self, cand_name, other_name):
        c = self.resolve(cand_name)
        e = self.resolve(other_name)
        gv = self.games_vs[c][e]
        adv = self.adv_raw[c][e]
        relv = self.rel_vs[c][e]
        gw = self.games_with[c][e]
        syn = self.syn_raw[c][e]
        relw = self.rel_with[c][e]
        print("\n=== " + self.names[c] + " 关于 " + self.names[e] + " 的数据 ===")
        print("  [作为对手-克制]")
        print("    对位样本: " + str(int(gv)) + " 场 | 胜率 " + str(round(100 * (adv + self.base[c]), 1)) +
              "% (基准" + str(round(100 * self.base[c], 1)) + "%)")
        print("    克制增量 " + str(round(100 * adv, 1)) + "%  可靠性 " + str(round(relv, 2)) +
              "  贡献 " + str(round(adv * relv, 4)))
        print("  [作为队友-协同]")
        print("    同队样本: " + str(int(gw)) + " 场 | 协同增量 " + str(round(100 * syn, 1)) +
              "%  可靠性 " + str(round(relw, 2)) + "  贡献 " + str(round(syn * relw, 4)))
        print("  位置占比(1/2/3/4/5): " + "/".join(str(round(100 * self.pos_share[c][k])) + "%" for k in range(5)))
        print("  是否辅助: " + str(bool(self.is_support[c])) + "\n")


def ask_position():
    while True:
        p = input("你打几号位 (1-5; 1安全 2中 3劣势 4游走 5硬辅; 回车=不限) > ").strip()
        if p == "":
            return None
        if p.lower() in ("q", "quit", "exit"):
            return "QUIT"
        if p in ("1", "2", "3", "4", "5"):
            return int(p)
        print("  请输入 1-5, 或回车跳过。")


def parse_heroes_interactive(adv, raw):
    out = []
    for tok in raw.replace("，", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            i = adv.resolve(tok)
            if i is not None:
                out.append(i)
        except AmbiguousHero as amb:
            print("  " + tok + " 可能是: " + "  ".join(str(n + 1) + "." + nm for n, nm in enumerate(amb.options)))
            sel = input("    选哪个? (1-" + str(len(amb.options)) + ", 回车跳过) > ").strip()
            if sel.isdigit() and 1 <= int(sel) <= len(amb.options):
                out.append(amb.idxs[int(sel) - 1])
            else:
                print("    已跳过 " + tok)
        except KeyError:
            print("  找不到英雄: " + tok + " (试试中文名/外号)")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--bracket", default=BRACKET_BASIC)
    ap.add_argument("--base-weight", type=float, default=0.4)
    ap.add_argument("--synergy-weight", type=float, default=1.0)
    ap.add_argument("--shrink-k", type=float, default=DEFAULT_K)
    ap.add_argument("--diagnose", action="store_true")
    ap.add_argument("--explain", nargs=2, metavar=("英雄", "另一英雄"))
    args = ap.parse_args()

    if (args.refresh or not cache_fresh()) and not args.diagnose and not args.explain:
        build_table(args.bracket)
    elif not os.path.exists(CACHE):
        build_table(args.bracket)

    try:
        adv = Advisor(shrink_k=args.shrink_k, base_weight=args.base_weight, synergy_weight=args.synergy_weight)
    except Exception as e:
        sys.exit("加载缓存失败 (" + str(e) + "); 删 " + CACHE + " 后重试 (或 --refresh)。")

    if args.diagnose:
        gv = adv.games_vs
        gw = adv.games_with
        print("=== Stratz 数据诊断 ===")
        print("克制: 有数据 " + str(int((gv > 0).sum())) + "/" + str(gv.size) +
              " (" + str(round(100 * (gv > 0).mean())) + "%), 样本中位 " + str(int(np.median(gv[gv > 0]))))
        print("协同: 有数据 " + str(int((gw > 0).sum())) + "/" + str(gw.size) +
              " (" + str(round(100 * (gw > 0).mean())) + "%), 样本中位 " + str(int(np.median(gw[gw > 0]))))
        print("位置: 100%覆盖, 分段 " + str(adv.bracket))
        return
    if args.explain:
        adv.explain(args.explain[0], args.explain[1])
        return

    age_h = (time.time() - adv.built_at) / 3600
    print("=" * 66)
    print(" Dota 2 选英雄助手 · Stratz 版 (中文名/外号/英文均可, 逗号分隔)")
    print(" 分段:" + str(adv.bracket) + "  缓存:" + str(round(age_h, 1)) + "h前  协同权重:" + str(adv.wsyn))
    print(" 克制(大样本高分段) + 协同(己方配合) + 真实1-5号位。输入 q 退出")
    print("=" * 66)
    while True:
        try:
            raw_e = input("\n敌方英雄 > ").strip()
            if raw_e.lower() in ("q", "quit", "exit"):
                break
            raw_a = input("己方英雄 > ").strip()
            if raw_a.lower() in ("q", "quit", "exit"):
                break
            pos = ask_position()
            if pos == "QUIT":
                break
            e_idx = parse_heroes_interactive(adv, raw_e)
            a_idx = parse_heroes_interactive(adv, raw_a)
            t0 = time.perf_counter()
            res = adv.recommend(e_idx, a_idx, pos=pos)
            dt = (time.perf_counter() - t0) * 1e6
            e_show = ", ".join(adv.names[i] for i in e_idx) or "-"
            a_show = ", ".join(adv.names[i] for i in a_idx) or "-"
            pos_show = POS_NAME[pos] if pos else "不限"
            print("\n敌方: " + e_show + "    己方: " + a_show)
            print("号位: " + pos_show + "    敌" + str(len(e_idx)) + "人 友" + str(len(a_idx)) + "人    " + str(round(dt)) + "微秒")
            wr_label = "位置胜率" if pos else "本版胜率"
            print(("%-20s" % "推荐") + ("%9s" % "综合分") + ("%10s" % wr_label) + ("%8s" % "克制") + ("%8s" % "协同"))
            print("-" * 60)
            for row in res:
                nm, sc, pw, ct, sy = row[:5]
                note = row[5] if len(row) > 5 else ""
                print(("%-20s" % nm) + ("%9.3f" % sc) + ("%10.3f" % pw) + ("%+8.3f" % ct) + ("%+8.3f" % sy) + "  " + note)
        except (EOFError, KeyboardInterrupt):
            break
    print("\n再见。")


if __name__ == "__main__":
    main()