#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dota 2 选英雄助手 图形界面。双击 启动.bat 打开。复用 dota_pick_stratz.py。"""
import os, sys, threading
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dota_pick_stratz as core


def get_token_or_ask(root):
    tok = core.load_token()
    if tok:
        return tok
    tok = simpledialog.askstring(
        "需要 Stratz Token",
        "首次使用需要 Stratz token(免费):\n"
        "1. 打开 stratz.com/api\n2. Steam 登录\n"
        "3. My Tokens -> Show Token Information\n"
        "4. 复制 eyJ... 粘到下面",
        parent=root, show="*")
    if not tok:
        return None
    tok = tok.strip()
    try:
        with open(os.path.join(HERE, ".env"), "w", encoding="utf-8") as f:
            f.write("STRATZ_TOKEN=" + tok + "\n")
    except Exception:
        pass
    os.environ["STRATZ_TOKEN"] = tok
    return tok


class GUI:
    POS = [("不限", None), ("1 安全核心", 1), ("2 中单", 2),
           ("3 劣势路", 3), ("4 游走辅助", 4), ("5 硬辅", 5)]

    def __init__(self, root):
        self.root = root
        self.adv = None
        root.title("Dota 2 选英雄助手")
        root.geometry("780x580")
        root.minsize(680, 480)

        self.status = tk.StringVar(value="正在初始化 ...")
        tk.Label(root, textvariable=self.status, anchor="w", bg="#2b2b2b",
                 fg="#9cdcfe", font=("微软雅黑", 9)).pack(side="bottom", fill="x")

        frm = tk.Frame(root, padx=12, pady=10)
        frm.pack(side="top", fill="x")
        tk.Label(frm, text="敌方英雄", font=("微软雅黑", 10)).grid(row=0, column=0, sticky="w", pady=4)
        self.enemy = tk.StringVar()
        tk.Entry(frm, textvariable=self.enemy, font=("微软雅黑", 11), width=46).grid(
            row=0, column=1, columnspan=3, sticky="we", pady=4, padx=(6, 0))
        tk.Label(frm, text="己方英雄", font=("微软雅黑", 10)).grid(row=1, column=0, sticky="w", pady=4)
        self.ally = tk.StringVar()
        tk.Entry(frm, textvariable=self.ally, font=("微软雅黑", 11), width=46).grid(
            row=1, column=1, columnspan=3, sticky="we", pady=4, padx=(6, 0))
        tk.Label(frm, text="(中文名/外号/英文均可, 逗号分隔; 例: 人马,撼地者)",
                 fg="#888", font=("微软雅黑", 8)).grid(row=2, column=1, columnspan=3, sticky="w")
        tk.Label(frm, text="你的号位", font=("微软雅黑", 10)).grid(row=3, column=0, sticky="w", pady=8)
        self.pos = tk.StringVar(value=self.POS[0][0])
        ttk.Combobox(frm, textvariable=self.pos, state="readonly",
                     values=[o[0] for o in self.POS], width=14,
                     font=("微软雅黑", 10)).grid(row=3, column=1, sticky="w", pady=8, padx=(6, 0))
        self.btn = tk.Button(frm, text="推  荐", font=("微软雅黑", 11, "bold"),
                             bg="#0e639c", fg="white", width=12, command=self.on_go)
        self.btn.grid(row=3, column=2, sticky="e", pady=8)
        self.btn.config(state="disabled")
        frm.columnconfigure(1, weight=1)
        root.bind("<Return>", lambda e: self.on_go())

        cols = ("hero", "score", "wr", "counter", "syn", "note")
        self.tree = ttk.Treeview(root, columns=cols, show="headings", height=14)
        for c, t, w in [("hero", "推荐英雄", 170), ("score", "综合分", 75),
                        ("wr", "胜率", 75), ("counter", "克制", 75),
                        ("syn", "协同", 75), ("note", "", 110)]:
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w" if c == "hero" else "center")
        self.tree.pack(side="top", fill="both", expand=True, padx=12, pady=(4, 8))
        threading.Thread(target=self._init, daemon=True).start()

    def _stat(self, m):
        self.root.after(0, lambda: self.status.set(m))

    def _init(self):
        res = {}
        done = threading.Event()
        def ask():
            res["t"] = get_token_or_ask(self.root)
            done.set()
        self.root.after(0, ask)
        done.wait()
        if not res.get("t"):
            self._stat("未提供 token, 无法使用, 重启再试。")
            return
        try:
            if core.cache_fresh():
                self._stat("加载本地数据 ...")
                self.adv = core.Advisor()
            else:
                self._stat("首次使用: 从 Stratz 拉数据(约一分钟) ...")
                core.build_table(core.BRACKET_BASIC)
                self.adv = core.Advisor()
        except Exception as e:
            self._stat("初始化失败: " + str(e))
            self.root.after(0, lambda: messagebox.showerror(
                "初始化失败", str(e) + "\n\n可能token无效或网络问题。删 stratz_cache.npz 后重启。"))
            return
        self._stat("就绪 · 分段 " + str(self.adv.bracket) + " · 输入英雄后点推荐")
        self.root.after(0, lambda: self.btn.config(state="normal"))

    def _parse(self, raw):
        out, bad = [], []
        for tok in raw.replace("，", ",").split(","):
            tok = tok.strip()
            if not tok:
                continue
            try:
                i = self.adv.resolve(tok)
                if i is not None:
                    out.append(i)
            except core.AmbiguousHero as a:
                c = self._choose(tok, a.options)
                if c is not None:
                    out.append(a.idxs[c])
            except KeyError:
                bad.append(tok)
        return out, bad

    def _choose(self, q, opts):
        w = tk.Toplevel(self.root)
        w.title("选择英雄")
        w.geometry("300x190")
        w.transient(self.root)
        w.grab_set()
        tk.Label(w, text="'" + q + "' 可能是:", font=("微软雅黑", 10), pady=8).pack()
        var = tk.IntVar(value=-1)
        sel = {"i": None}
        for i, o in enumerate(opts):
            tk.Radiobutton(w, text=o, variable=var, value=i, font=("微软雅黑", 10)).pack(anchor="w", padx=30)
        def ok():
            if var.get() >= 0:
                sel["i"] = var.get()
            w.destroy()
        tk.Button(w, text="确定", command=ok, width=10).pack(pady=10)
        self.root.wait_window(w)
        return sel["i"]

    def on_go(self):
        if self.adv is None:
            return
        e, eb = self._parse(self.enemy.get())
        a, ab = self._parse(self.ally.get())
        if eb + ab:
            messagebox.showwarning("有英雄没认出", "已跳过: " + ", ".join(eb + ab))
        pos = dict(self.POS)[self.pos.get()]
        try:
            res = self.adv.recommend(e, a, pos=pos, top=15)
        except Exception as ex:
            messagebox.showerror("出错", str(ex))
            return
        for r in self.tree.get_children():
            self.tree.delete(r)
        for r in res:
            nm, sc, pw, ct, sy = r[:5]
            note = r[5] if len(r) > 5 else ""
            self.tree.insert("", "end", values=(
                nm, "%.3f" % sc, "%.3f" % pw, "%+.3f" % ct, "%+.3f" % sy, note))
        es = ", ".join(self.adv.names[i] for i in e) or "无"
        als = ", ".join(self.adv.names[i] for i in a) or "无"
        self.status.set("敌: " + es + " | 友: " + als + " | 号位: " + self.pos.get())


def main():
    root = tk.Tk()
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    GUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()