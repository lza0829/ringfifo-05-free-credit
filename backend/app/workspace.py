# -*- coding: utf-8 -*-
"""跑 iverilog 仿真与 yosys 综合；解析节拍表、信用对账与锁存告警。

信用（剩余可写格）的真值全部来自 RTL 输出 free_credit 与测试台同拍打印的 cr 列，
后端只做核对，不另造读数。红态证据通过临时替换 RTL 里的信用表示生成，
页面文案不参与任何门闩判定。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .catalog import DRILLS, INSTANCES

DEPTHS = {0: 8, 1: 16, 2: 32}
DEPTH_NAMES = {0: "浅", 1: "中", 2: "深"}

# 负例变体：把信用写成与满空无关的常数。只用于证明门闩会红，不进入正常仿真。
LIAR_CREDIT_LINE = "    assign free_credit = DEPTH; // 负例：信用写成常数，与满空无关\n"
PAGE_LIAR_LINE = "满态信用为零（页面自称）"


@dataclass
class RunStats:
    sim_count: int = 0
    synth_count: int = 0
    drill_count: int = 0
    process_faults: int = 0
    last_sim_ms: float = 0.0
    last_synth_ms: float = 0.0
    history: list[dict[str, Any]] = field(default_factory=list)


def _stamp() -> dict[str, Any]:
    return {
        "时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        "毫秒时间戳": int(datetime.now().timestamp() * 1000),
    }


class RingWorkspace:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.rtl = self.root / "rtl"
        self.tb = self.root / "tb"
        self.synth_dir = self.root / "synth"
        self.evidence_dir = Path(os.environ.get("环队证据目录") or (self.root / "evidence"))
        self.stats = RunStats()
        self._last_sim: dict[str, Any] | None = None
        self._last_synth: dict[str, Any] | None = None
        self._run_seq = 0
        self._iverilog = shutil.which("iverilog")
        self._vvp = shutil.which("vvp")
        self._yosys = shutil.which("yosys")
        # 便携工具链（例如把 deb 解到用户目录）可用环境变量指定 ivl 模块目录
        self._iverilog_b = os.environ.get("IVERILOG_B") or ""
        # 同一进程内串行化仿真/综合，避免并发请求把临时目录与计数搅乱
        self._lock = threading.RLock()

    def catalog_view(self) -> dict[str, Any]:
        return {"实例": INSTANCES, "说明": "三套环深可供切换演阵与仿真；信用为环内剩余可写格。"}

    def tool_status(self) -> dict[str, Any]:
        return {
            "仿真器": bool(self._iverilog and self._vvp),
            "综合器": bool(self._yosys),
            "说明": "缺工具时门闩记为未过，须在容器内安装工具链。",
        }

    # ---------- 解析 ----------
    def _parse_rows(self, log: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        pat = re.compile(
            r"ROW\s+(\d+)\s+sel=(\d+)\s+wr=(\d+)\s+wd=([0-9a-fA-F]+)\s+rd=(\d+)\s+rdv=([0-9a-fA-F]+)\s+"
            r"full=(\d+)\s+empty=(\d+)\s+af=(\d+)\s+ae=(\d+)\s+lvl=(\d+)\s+cr=(\d+)"
            r"(?:\s+rst=(\d+))?"
        )
        for m in pat.finditer(log):
            rows.append(
                {
                    "节拍": int(m.group(1)),
                    "深度档": int(m.group(2)),
                    "写使能": "是" if m.group(3) == "1" else "否",
                    "写数据": m.group(4).upper(),
                    "读使能": "是" if m.group(5) == "1" else "否",
                    "读数据": m.group(6).upper(),
                    "满": "是" if m.group(7) == "1" else "否",
                    "空": "是" if m.group(8) == "1" else "否",
                    "几乎满": "是" if m.group(9) == "1" else "否",
                    "几乎空": "是" if m.group(10) == "1" else "否",
                    "水位": int(m.group(11)),
                    "信用": int(m.group(12)),
                    "复位": (m.group(13) == "0") if m.group(13) is not None else False,
                }
            )
        return rows

    def _parse_snaps(self, log: str) -> list[dict[str, Any]]:
        snaps = []
        pat = re.compile(
            r"(FULLSNAP|HALFSNAP)\s+sel=(\d+)\s+round=(\d+)\s+lvl=(\d+)\s+cr=(\d+)"
        )
        for m in pat.finditer(log):
            snaps.append(
                {
                    "类型": "满态" if m.group(1) == "FULLSNAP" else "半满",
                    "深度档": int(m.group(2)),
                    "轮": int(m.group(3)),
                    "水位": int(m.group(4)),
                    "信用": int(m.group(5)),
                }
            )
        return snaps

    def _parse_rounds(self, log: str) -> dict[int, dict[str, int]]:
        rounds: dict[int, dict[str, int]] = {}
        pat = re.compile(r"ROUNDS\s+sel=(\d+)\s+rounds=(\d+)\s+near_full=(\d+)")
        for m in pat.finditer(log):
            rounds[int(m.group(1))] = {"轮数": int(m.group(2)), "满态附近": int(m.group(3))}
        return rounds

    # ---------- 信用对账 ----------
    def _analyze_credit(
        self,
        rows: list[dict[str, Any]],
        snaps: list[dict[str, Any]],
        rounds: dict[int, dict[str, int]],
    ) -> dict[str, Any]:
        issues: list[str] = []
        full_rise_issues: list[str] = []
        switch_issues: list[str] = []
        step_issues: list[str] = []

        tracked: dict[int, int] = {}
        prev: dict[str, Any] | None = None
        switch_rows: list[dict[str, Any]] = []

        for r in rows:
            sel = r["深度档"]
            lvl = r["水位"]
            cr = r["信用"]
            depth = DEPTHS[sel]
            is_full = r["满"] == "是"
            is_empty = r["空"] == "是"

            if lvl + cr != depth:
                issues.append(f"节拍{r['节拍']}：水位{lvl}+信用{cr}≠深度{depth}")
            if not is_full and cr == 0:
                issues.append(f"节拍{r['节拍']}：未满却信用为零")
            if is_full and cr != 0:
                issues.append(f"节拍{r['节拍']}：已满却信用为 {cr}")
            if is_empty and cr != depth:
                issues.append(f"节拍{r['节拍']}：空却信用 {cr}≠{depth}")

            if r["复位"]:
                tracked.clear()
                prev = r
                continue

            if prev is not None and not prev["复位"]:
                if prev["深度档"] == sel:
                    # 满沿 / 信用归零沿同拍
                    if prev["满"] == "否" and is_full:
                        if cr != 0:
                            full_rise_issues.append(f"节拍{r['节拍']}：满升沿信用={cr}非零")
                        if prev["信用"] != 1:
                            full_rise_issues.append(
                                f"节拍{r['节拍']}：满升沿前一拍信用={prev['信用']}非1"
                            )
                    if prev["满"] == "是" and not is_full:
                        if cr == 0:
                            full_rise_issues.append(f"节拍{r['节拍']}：满落沿信用仍零")
                        if prev["信用"] != 0:
                            full_rise_issues.append(
                                f"节拍{r['节拍']}：满落沿前一拍信用={prev['信用']}非零"
                            )
                    # 信用单步：入队降一、出队升一、同拍读写保持、空读/满写均不得动信用。
                    # 节拍表里本拍的 wr/rd 就是该沿施加的激励，故用本拍使能、
                    # 与本拍之前的水位来判断空读抑制与满写抑制。
                    pw = r["写使能"] == "是"
                    pr = r["读使能"] == "是"
                    if pw and not pr:
                        if prev["满"] == "是":
                            # 满写抑制：信用必须不动
                            if cr != prev["信用"]:
                                step_issues.append(
                                    f"节拍{r['节拍']}：满写后信用{prev['信用']}→{cr}变动"
                                )
                        else:
                            if cr != prev["信用"] - 1:
                                step_issues.append(
                                    f"节拍{r['节拍']}：入队后信用{prev['信用']}→{cr}非降一"
                                )
                    elif pr and not pw:
                        if prev["水位"] == 0:
                            # 空读抑制：信用必须不动
                            if cr != prev["信用"]:
                                step_issues.append(
                                    f"节拍{r['节拍']}：空读后信用{prev['信用']}→{cr}变动"
                                )
                        else:
                            if cr != prev["信用"] + 1:
                                step_issues.append(
                                    f"节拍{r['节拍']}：出队后信用{prev['信用']}→{cr}非升一"
                                )
                    elif pw and pr:
                        if prev["水位"] != 0:
                            if cr != prev["信用"]:
                                step_issues.append(
                                    f"节拍{r['节拍']}：同拍读写信用{prev['信用']}→{cr}变动"
                                )
                    else:
                        if cr != prev["信用"]:
                            step_issues.append(f"节拍{r['节拍']}：空闲信用{prev['信用']}→{cr}变动")
                else:
                    # 切档：新档读数必须按新档自身深度成立，且不得沿用旧档账
                    switch_rows.append(r)
                    if lvl + cr != depth:
                        switch_issues.append(
                            f"节拍{r['节拍']}：切到{sel}档后水位{lvl}+信用{cr}≠{depth}"
                        )
                    if sel in tracked:
                        if tracked[sel] != lvl:
                            switch_issues.append(
                                f"节拍{r['节拍']}：切回{sel}档水位{tracked[sel]}→{lvl}串账"
                            )
                    else:
                        if lvl != 0:
                            switch_issues.append(f"节拍{r['节拍']}：切入{sel}档水位{lvl}非空")
            tracked[sel] = lvl
            prev = r

        # 满态快照：每一轮满态的信用必须为零
        snap_issues: list[str] = []
        for s in snaps:
            if s["类型"] != "满态":
                continue
            if s["信用"] != 0:
                snap_issues.append(
                    f"{DEPTH_NAMES[s['深度档']]}档第{s['轮']}轮满态信用={s['信用']}非零"
                )
            if s["水位"] != DEPTHS[s["深度档"]]:
                snap_issues.append(
                    f"{DEPTH_NAMES[s['深度档']]}档第{s['轮']}轮满态水位={s['水位']}非满"
                )

        # 每档至少三轮，满态附近至少累计五轮
        tier_issues: list[str] = []
        for sel in (0, 1, 2):
            stat = rounds.get(sel, {"轮数": 0, "满态附近": 0})
            if stat["轮数"] < 3:
                tier_issues.append(f"{DEPTH_NAMES[sel]}档轮数{stat['轮数']}<3")
            if stat["满态附近"] < 5:
                tier_issues.append(f"{DEPTH_NAMES[sel]}档满态附近{stat['满态附近']}<5")

        ok = not (issues or full_rise_issues or step_issues or snap_issues or tier_issues or switch_issues)
        return {
            "通过": ok,
            "问题": issues + full_rise_issues + step_issues + snap_issues + tier_issues + switch_issues,
            "信用守恒问题": len(issues),
            "满沿同拍问题": len(full_rise_issues),
            "单步信用问题": len(step_issues),
            "满态快照问题": len(snap_issues),
            "轮次问题": len(tier_issues),
            "切档问题": len(switch_issues),
            "满态快照": [s for s in snaps if s["类型"] == "满态"],
            "半满快照": [s for s in snaps if s["类型"] == "半满"],
            "轮次": {DEPTH_NAMES[k]: v for k, v in sorted(rounds.items())},
            "切档次数": len(switch_rows),
            "满沿同拍": len(full_rise_issues) == 0,
            "切档隔离": len(switch_issues) == 0,
            "单步信用": len(step_issues) == 0,
        }

    # ---------- 仿真 ----------
    def _compile_and_run(self, rtl_files: list[Path], tb_file: Path, workdir: Path) -> str:
        out_vvp = workdir / "tb.vvp"
        cmd_c = [
            self._iverilog,
            "-g2012",
            "-o",
            str(out_vvp),
            *[str(p) for p in rtl_files],
            str(tb_file),
        ]
        if self._iverilog_b:
            cmd_c.insert(1, "-B")
            cmd_c.insert(2, self._iverilog_b)
        c = subprocess.run(cmd_c, capture_output=True, text=True, timeout=120)
        if c.returncode != 0:
            raise RuntimeError((c.stdout or "") + (c.stderr or ""))
        r = subprocess.run(
            [self._vvp, str(out_vvp)], capture_output=True, text=True, timeout=120, cwd=str(workdir)
        )
        return (r.stdout or "") + (r.stderr or "")

    def _make_liar_rtl(self, workdir: Path) -> list[Path]:
        """在临时目录生成信用撒谎变体；正常 RTL 不动。"""
        sub = workdir / "rtl"
        sub.mkdir(parents=True, exist_ok=True)
        for name in ("ring_fifo.v", "ring_fifo_top.v"):
            shutil.copyfile(self.rtl / name, sub / name)
        src = (sub / "ring_fifo.v").read_text(encoding="utf-8")
        src = re.sub(
            r"\s*assign free_credit = DEPTH - level;[^\n]*\n",
            "\n" + LIAR_CREDIT_LINE,
            src,
        )
        (sub / "ring_fifo.v").write_text(src, encoding="utf-8")
        return [sub / "ring_fifo.v", sub / "ring_fifo_top.v"]

    def _make_page_only(self, sim: dict[str, Any]) -> dict[str, Any]:
        """负例：只改页面信用文案与末态信用展示，RTL 节拍一行不动。

        门闩只认节拍表与 free_credit 同拍读数，因此这种「页面冒充」必须仍判红。
        """
        forged = dict(sim)
        forged["信用文案"] = PAGE_LIAR_LINE
        forged["页面自称信用"] = 0
        forged["末态信用"] = 0
        forged["信用来源"] = "页面文案冒充"
        return forged

    def run_sim(self, variant: str = "normal", label: str = "") -> dict[str, Any]:
        with self._lock:
            return self._run_sim_impl(variant, label)

    def _run_sim_impl(self, variant: str, label: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        self._run_seq += 1
        ticket = _stamp()
        ticket["轮次"] = self._run_seq
        if label:
            ticket["标记"] = label

        if not (self._iverilog and self._vvp):
            self.stats.process_faults += 1
            self.stats.sim_count += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_sim_ms = ms
            out = {
                "通过": False,
                "失败条数": 1,
                "耗时毫秒": round(ms, 2),
                "节拍": [],
                "满态快照": [],
                "信用对账": {"通过": False, "问题": ["未找到仿真器"]},
                "信用来源": "仿真器缺失",
                "日志摘要": "未找到仿真器，无法跑波形对拍",
                "末态水位": None,
                "末态满": None,
                "末态空": None,
                "末态信用": None,
                "末态深度档": None,
                "轮次": self._run_seq,
                "时间": ticket["时间"],
                "毫秒时间戳": ticket["毫秒时间戳"],
                "变体": variant,
            }
            self._last_sim = out
            self.stats.history.append({"时间": ticket["时间"], "动作": "仿真", "结果": "未过"})
            return out

        try:
            with tempfile.TemporaryDirectory(prefix="ringfifo-sim-") as td:
                work = Path(td)
                if variant == "liar_credit":
                    rtl_files = self._make_liar_rtl(work)
                    tb_file = work / "tb_ring_fifo.v"
                    shutil.copyfile(self.tb / "tb_ring_fifo.v", tb_file)
                else:
                    rtl_files = [self.rtl / "ring_fifo.v", self.rtl / "ring_fifo_top.v"]
                    tb_file = self.tb / "tb_ring_fifo.v"
                log = self._compile_and_run(rtl_files, tb_file, work)
        except Exception as ex:  # noqa: BLE001
            self.stats.process_faults += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_sim_ms = ms
            self.stats.sim_count += 1
            out = {
                "通过": False,
                "失败条数": 1,
                "耗时毫秒": round(ms, 2),
                "节拍": [],
                "满态快照": [],
                "信用对账": {"通过": False, "问题": [f"仿真异常: {ex}"]},
                "信用来源": "仿真异常",
                "日志摘要": f"仿真异常: {ex}",
                "末态水位": None,
                "末态满": None,
                "末态空": None,
                "末态信用": None,
                "末态深度档": None,
                "轮次": self._run_seq,
                "时间": ticket["时间"],
                "毫秒时间戳": ticket["毫秒时间戳"],
                "变体": variant,
            }
            self._last_sim = out
            return out

        rows = self._parse_rows(log)
        snaps = self._parse_snaps(log)
        rounds = self._parse_rounds(log)
        fail_n = 0
        m = re.search(r"FAIL\s+count=(\d+)", log)
        if m:
            fail_n = int(m.group(1))
        elif "PASS all" not in log:
            fail_n = max(1, len(re.findall(r"^FAIL", log, re.M)))
        credit = self._analyze_credit(rows, snaps, rounds)
        last = rows[-1] if rows else None

        # 四屏同票：入队席信用 / 水位牌占用 / 波迹满列 / 摘要，取同一轮同一末态
        depth = DEPTHS[last["深度档"]] if last else None
        enq_credit = last["信用"] if last else None
        level_occ = last["水位"] if last else None
        wave_full = last["满"] if last else None
        same_round = (
            last is not None
            and level_occ + enq_credit == depth
            and (wave_full == "是") == (enq_credit == 0)
        )
        four_view = {
            "通过": bool(same_round) and bool(credit["通过"]),
            "轮次": self._run_seq,
            "时间": ticket["时间"],
            "入队席信用": enq_credit,
            "水位牌占用": level_occ,
            "波迹满列": wave_full,
            "摘要信用": enq_credit,
            "深度": depth,
            "说明": "四者取自同一轮仿真同一末态；任一不一致即整票未过",
        }

        ms = (time.perf_counter() - t0) * 1000
        self.stats.last_sim_ms = ms
        self.stats.sim_count += 1
        source = "rtl-free-credit" if variant == "normal" else "rtl-free-credit-常数负例"
        out = {
            "通过": fail_n == 0 and bool(rows),
            "失败条数": fail_n,
            "耗时毫秒": round(ms, 2),
            "节拍": rows,
            "日志摘要": "仿真通过" if fail_n == 0 else f"仿真未过，失败 {fail_n} 条",
            "末态水位": last["水位"] if last else None,
            "末态满": last["满"] if last else None,
            "末态空": last["空"] if last else None,
            "末态信用": last["信用"] if last else None,
            "末态深度档": last["深度档"] if last else None,
            "末态深度": depth,
            "满态快照": credit["满态快照"],
            "半满快照": credit["半满快照"],
            "轮次统计": credit["轮次"],
            "信用对账": credit,
            "信用来源": source,
            "满沿同拍": credit["满沿同拍"],
            "切档隔离": credit["切档隔离"],
            "单步信用": credit["单步信用"],
            "四屏同票": four_view,
            "轮次": self._run_seq,
            "时间": ticket["时间"],
            "毫秒时间戳": ticket["毫秒时间戳"],
            "变体": variant,
            "信用文案": "信用取自 RTL free_credit 与同拍 cr 列",
        }
        self._last_sim = out
        self.stats.history.append(
            {
                "时间": ticket["时间"],
                "动作": "仿真",
                "标记": label,
                "耗时毫秒": round(ms, 2),
                "结果": "通过" if out["通过"] else "未过",
            }
        )
        return out

    def run_synth(self) -> dict[str, Any]:
        with self._lock:
            return self._run_synth_impl()

    def _run_synth_impl(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        if not self._yosys:
            self.stats.process_faults += 1
            self.stats.synth_count += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_synth_ms = ms
            out = {
                "通过": False,
                "锁存告警": 1,
                "耗时毫秒": round(ms, 2),
                "说明": "未找到综合器，无法检查锁存",
                "时间": _stamp()["时间"],
            }
            self._last_synth = out
            return out

        # 锁存检查用确定性流程：proc 把组合倾向展开成 $dlatch，techmap 再落到
        # $_DLATCH_* 单元，正则只认这两个名字。不跑 ABC 技术映射，耗时稳定且不破预算。
        script = f"""
read_verilog {self.rtl / 'ring_fifo.v'} {self.rtl / 'ring_fifo_top.v'}
hierarchy -check -top ring_fifo_top
proc; opt
memory; opt
techmap; opt
check -assert
stat
"""
        try:
            r = subprocess.run(
                [self._yosys, "-Q", "-p", script],
                capture_output=True,
                text=True,
                timeout=180,
                cwd=str(self.root),
            )
            log = (r.stdout or "") + (r.stderr or "")
        except Exception as ex:  # noqa: BLE001
            self.stats.process_faults += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_synth_ms = ms
            self.stats.synth_count += 1
            out = {
                "通过": False,
                "锁存告警": 1,
                "耗时毫秒": round(ms, 2),
                "说明": f"综合异常: {ex}",
                "时间": _stamp()["时间"],
            }
            self._last_synth = out
            return out

        # 只认「stat 单元表里的锁存单元」和前端明确报的 inferred latch；
        # 不认调试行里临时 $procdff($dlatch)（那是异步复位触发器的内部表示，
        # 最终会落成 $adffe，并非真锁存）。
        latch_hits = len(re.findall(r"inferred latch", log, re.I))
        latch_hits += len(
            re.findall(r"^\s+(\$dlatch|\$_DLATCH[A-Z_]*)\s+\d+\s*$", log, re.M)
        )
        ms = (time.perf_counter() - t0) * 1000
        self.stats.last_synth_ms = ms
        self.stats.synth_count += 1
        ok = r.returncode == 0 and latch_hits == 0
        out = {
            "通过": ok,
            "锁存告警": latch_hits,
            "耗时毫秒": round(ms, 2),
            "说明": "综合无锁存告警" if ok else f"综合未过或出现锁存告警 {latch_hits}",
            "时间": _stamp()["时间"],
        }
        self._last_synth = out
        self.stats.history.append(
            {
                "时间": out["时间"],
                "动作": "综合",
                "耗时毫秒": round(ms, 2),
                "结果": "通过" if ok else "未过",
            }
        )
        return out

    # ---------- 视图 ----------
    def level_view(self) -> dict[str, Any]:
        with self._lock:
            sim = self._last_sim or self.run_sim()
            level = sim.get("末态水位")
            credit = sim.get("末态信用")
            depth = sim.get("末态深度")
            return {
                "水位": level,
                "占用": f"{level}/{depth}" if level is not None and depth else None,
                "占用比": (round(level / depth, 3) if level is not None and depth else None),
                "满": sim.get("末态满"),
                "空": sim.get("末态空"),
                "信用": credit,
                "深度": depth,
                "深度档": sim.get("末态深度档"),
                "轮次": sim.get("轮次"),
                "时间": sim.get("时间"),
                "仿真通过": sim.get("通过"),
                "信用来源": sim.get("信用来源"),
                "入队席信用": (sim.get("四屏同票") or {}).get("入队席信用"),
                "水位牌占用": (sim.get("四屏同票") or {}).get("水位牌占用"),
                "波迹满列": (sim.get("四屏同票") or {}).get("波迹满列"),
                "四屏同票": bool((sim.get("四屏同票") or {}).get("通过")),
                "说明": "取最近一次仿真末态；水位牌占用、入队席信用、波迹满列同轮同票。",
            }

    def wave_view(self) -> dict[str, Any]:
        with self._lock:
            sim = self._last_sim or self.run_sim()
            return {
                "节拍": sim.get("节拍") or [],
                "满态快照": sim.get("满态快照") or [],
                "摘要": sim.get("日志摘要"),
                "通过": sim.get("通过"),
                "轮次": sim.get("轮次"),
                "时间": sim.get("时间"),
                "信用来源": sim.get("信用来源"),
            }

    def run_drill(self, code: str) -> dict[str, Any]:
        meta = next((d for d in DRILLS if d["编号"] == code), None)
        if not meta:
            raise ValueError(f"未知演阵 {code}")
        with self._lock:
            sim = self.run_sim()
            self.stats.drill_count += 1
        ok = False
        detail = ""
        rows = sim.get("节拍") or []
        credit = sim.get("信用对账") or {}
        snaps = sim.get("满态快照") or []

        if code == "A08":
            ok = bool(sim.get("通过"))
            detail = sim.get("日志摘要") or ""
        elif code == "A01":
            ok = any(r["空"] == "是" and r["水位"] == 0 and r["深度档"] == 0 for r in rows)
            detail = "空读段可见" if ok else "未见空水位零"
        elif code == "A05":
            ok = any(r["满"] == "是" and r["水位"] == 8 and r["深度档"] == 0 and r["信用"] == 0 for r in rows)
            detail = "浅环满态信用零可见" if ok else "未见满态信用零"
        elif code == "A06":
            saw_full = False
            ok = False
            for r in rows:
                if r["深度档"] == 0 and r["满"] == "是":
                    saw_full = True
                if saw_full and r["深度档"] == 0 and r["水位"] == 0 and r["空"] == "是" and r["信用"] == 8:
                    ok = True
                    break
            detail = "复位清零且信用回满额" if ok else "复位后未清零"
        elif code == "A07":
            ok = any(r["深度档"] == 1 and r["水位"] == 10 for r in rows)
            detail = "中环十写入队可见" if ok else "未见中环水位十"
        elif code == "A03":
            ok = any(r["深度档"] == 0 and r["水位"] == 5 for r in rows)
            detail = "五写入队可见" if ok else "未见水位五"
        elif code == "A04":
            ok = any(r["深度档"] == 0 and r["水位"] == 3 for r in rows)
            detail = "半出队回落可见" if ok else "未见水位三"
        elif code == "A02":
            ok = False
            for i, r in enumerate(rows):
                if r["满"] == "是" and r["深度档"] == 0:
                    for r2 in rows[i + 1 : i + 4]:
                        if r2["水位"] == r["水位"] and r2["信用"] == r["信用"]:
                            ok = True
                            break
                if ok:
                    break
            detail = "满写抑制且信用不动" if ok else "未见满写抑制"
        elif code == "A09":
            ok = any(r["深度档"] == 2 and r["水位"] == 20 for r in rows)
            detail = "深环二十写入队可见" if ok else "未见深环水位二十"
        elif code == "A10":
            ok = any(r["深度档"] == 2 and r["水位"] == 12 for r in rows)
            detail = "深环半出回落可见" if ok else "未见深环水位十二"
        elif code == "A11":
            ok = any(r["满"] == "是" and r["几乎满"] == "是" and r["深度档"] == 0 for r in rows)
            detail = "几乎满线可见" if ok else "未见几乎满"
        elif code == "A12":
            ok = any(
                r["满"] == "是" and r["水位"] == 8 and r["深度档"] == 0 and r["信用"] == 0
                for r in rows
            )
            detail = "同拍读写后满态仍可见且信用零" if ok else "未见满态守恒"
        elif code == "A13":
            ok = bool(credit.get("单步信用")) and sim.get("信用来源") == "rtl-free-credit"
            detail = "入队信用降一、出队升一、同拍读写保持" if ok else "信用单步未对齐"
        elif code == "A14":
            ok = bool(snaps) and all(s["信用"] == 0 for s in snaps) and bool(credit.get("满沿同拍"))
            detail = f"满态快照 {len(snaps)} 处信用全零，满沿同拍" if ok else "满态信用未归零"
        elif code == "A15":
            ok = bool(credit.get("通过")) and all(
                v["轮数"] >= 3 and v["满态附近"] >= 5 for v in (credit.get("轮次") or {}).values()
            )
            detail = "三档各三轮满半往返，满态附近累计过五" if ok else "轮次或满态附近不足"
        elif code == "A16":
            ok = bool(credit.get("切档隔离")) and int(credit.get("切档次数") or 0) > 0
            detail = f"切档 {credit.get('切档次数')} 次，旧档信用账未串新档" if ok else "切档串账"
        else:
            ok = bool(sim.get("通过"))
            detail = "整包仿真口径"

        # 整门一致：演阵不得在信用对账已红时单独勾通过，
        # 否则会出现「演阵一个勾、导出摘要一个叉」的整门错。
        # A08 也不例外：整包仿真收口同样要求失败条数 0 且信用对账通过。
        credit_ok = bool(credit.get("通过"))
        ok = ok and sim.get("失败条数", 1) == 0 and credit_ok
        return {
            "编号": code,
            "标题": meta["标题"],
            "核对通过": bool(ok),
            "说明": detail,
            "耗时毫秒": sim.get("耗时毫秒"),
            "轮次": sim.get("轮次"),
            "进程异常": 0,
        }

    def run_all_drills(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        rows = [self.run_drill(d["编号"]) for d in DRILLS]
        ms = (time.perf_counter() - t0) * 1000
        fails = sum(1 for r in rows if not r["核对通过"])
        return {
            "明细": rows,
            "未过条数": fails,
            "耗时毫秒": round(ms, 2),
            "进程异常合计": self.stats.process_faults,
            "整批通过": fails == 0,
        }

    def reconcile_view(self) -> dict[str, Any]:
        with self._lock:
            sim = self._last_sim or self.run_sim()
            four = sim.get("四屏同票") or {}
            return {
                "轮次": sim.get("轮次"),
                "时间": sim.get("时间"),
                "信用来源": sim.get("信用来源"),
                "入队席信用": four.get("入队席信用"),
                "水位牌占用": four.get("水位牌占用"),
                "波迹满列": four.get("波迹满列"),
                "摘要信用": four.get("摘要信用"),
                "深度": four.get("深度"),
                "通过": bool(four.get("通过")),
                "同轮同票": bool(four.get("通过")),
                "信用对账": sim.get("信用对账"),
                "满态快照": sim.get("满态快照"),
                "说明": "四屏读数取自同一轮仿真同一末态；如反相则整票未过。",
            }

    # ---------- 导出与证据 ----------
    def _summary_lines(
        self, sim: dict[str, Any], synth: dict[str, Any], gates: dict[str, Any], mark: str
    ) -> list[str]:
        four = sim.get("四屏同票") or {}
        credit = sim.get("信用对账") or {}
        rounds = sim.get("轮次统计") or {}
        snaps = sim.get("满态快照") or []
        lines = [
            "环队 · 队况摘要",
            f"导出标记：{mark}",
            f"轮次：{sim.get('轮次')} · 时间：{sim.get('时间')} · 毫秒时间戳：{sim.get('毫秒时间戳')}",
            f"信用来源：{sim.get('信用来源')}（RTL free_credit / 同拍 cr 列）",
            (
                f"仿真：{'通过' if sim.get('通过') else '未过'} · 失败 {sim.get('失败条数')} · "
                f"耗时 {sim.get('耗时毫秒')} ms（预算 {self._sim_limit_ms()} ms）"
            ),
            (
                f"末态：档={sim.get('末态深度档')} 深度={sim.get('末态深度')} "
                f"占用={four.get('水位牌占用')} 信用={four.get('入队席信用')} "
                f"满={four.get('波迹满列')} 空={sim.get('末态空')}"
            ),
            (
                "四屏同票："
                f"入队席信用={four.get('入队席信用')} · 水位牌占用={four.get('水位牌占用')} · "
                f"波迹满列={four.get('波迹满列')} · 摘要信用={four.get('摘要信用')} · "
                f"同轮={'是' if four.get('通过') else '否'}"
            ),
            (
                "轮次统计："
                + " · ".join(
                    f"{k}档 {v.get('轮数')}轮/满态附近{v.get('满态附近')}" for k, v in rounds.items()
                )
            ),
            (
                f"信用对账：{'通过' if credit.get('通过') else '未过'} · "
                f"问题 {len(credit.get('问题') or [])} · 切档 {credit.get('切档次数')} 次 · "
                f"切档隔离={'通过' if credit.get('切档隔离') else '未过'} · "
                f"满沿同拍={'通过' if credit.get('满沿同拍') else '未过'}"
            ),
            f"满态信用零：{'是' if snaps and all(s.get('信用') == 0 for s in snaps) else '否'} · "
            f"满态快照 {len(snaps)} 处",
            "满态快照：",
        ]
        for s in snaps:
            lines.append(
                f"- {DEPTH_NAMES.get(s['深度档'], s['深度档'])}档 第{s['轮']}轮 · "
                f"水位={s['水位']} · 信用={s['信用']}"
            )
        if not snaps:
            lines.append("- （无）")
        lines.append(
            f"综合：{'通过' if synth.get('通过') else '未过'} · 锁存告警 {synth.get('锁存告警')} · "
            f"耗时 {synth.get('耗时毫秒')} ms（预算 {self._synth_limit_ms()} ms）"
        )
        lines.append("门闩：")
        for name, g in gates.items():
            lines.append(f"- {name}：{'过' if g['通过'] else '未过'} · {g['说明']}")
        lines.append(
            f"进程异常：{self.stats.process_faults}（上限 0）· "
            f"仿真次数 {self.stats.sim_count} · 综合次数 {self.stats.synth_count}"
        )
        lines.append("实例：")
        for inst in INSTANCES:
            lines.append(f"- 〔{inst['编号']}〕{inst['队名']} · 深{inst['深度']} · 位宽{inst['位宽']}")
        return lines

    def _sim_limit_ms(self) -> float:
        return float(os.environ.get("仿真耗时上限毫秒") or 15000)

    def _synth_limit_ms(self) -> float:
        return float(os.environ.get("综合耗时上限毫秒") or 20000)

    def export_summary(self, gates: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            if self._last_sim is None:
                self.run_sim()
            if self._last_synth is None:
                self.run_synth()
            sim = self._last_sim or {}
            synth = self._last_synth or {}
            gates = gates or {}
            mark = sim.get("变体", "normal")
            lines = self._summary_lines(sim, synth, gates, mark)
            # 整门一致：摘要的整包通过必须与演阵、信用对账同一个口径，
            # 避免「演阵一个勾、导出摘要一个叉」。
            credit_ok = bool((sim.get("信用对账") or {}).get("通过"))
            doc_pass = (
                all(g["通过"] for g in gates.values()) if gates else bool(sim.get("通过"))
            ) and credit_ok
            return {
                "标题": "队况摘要",
                "正文": "\n".join(lines),
                "行": [{"内容": ln} for ln in lines],
                "整包通过": doc_pass,
                "轮次": sim.get("轮次"),
                "时间": sim.get("时间"),
                "信用": sim.get("末态信用"),
                "四屏同票": sim.get("四屏同票"),
            }

    def capture_evidence(self, gates_factory) -> dict[str, Any]:
        """生成红/绿两份导出，时间戳与轮次都可区分，落盘到证据目录。"""
        with self._lock:
            return self._capture_evidence_impl(gates_factory)

    def _evidence_dir_writable(self) -> Path:
        """优先写工程内证据目录；只读挂载时退回临时目录，保证红/绿导出一定落盘。"""
        try:
            self.evidence_dir.mkdir(parents=True, exist_ok=True)
            probe = self.evidence_dir / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return self.evidence_dir
        except OSError:
            fallback = Path(tempfile.gettempdir()) / "ringfifo-evidence"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback

    def _capture_evidence_impl(self, gates_factory) -> dict[str, Any]:
        target = self._evidence_dir_writable()

        green = self.run_sim(label="绿态")
        synth = self.run_synth()
        green_gates = gates_factory({"仿真": green, "综合": synth})
        green_text = self.export_summary(green_gates)["正文"]

        red = self.run_sim(variant="liar_credit", label="红态")
        # 红态不重跑综合，沿用同一轮综合耗时，避免凭空追加进程风险
        red_gates = gates_factory({"仿真": red, "综合": synth})
        red_text = self.export_summary(red_gates)["正文"]

        # 负例二：只改页面信用文案，门闩仍看 RTL 节拍 → 不得变绿
        forged = self._make_page_only(red)
        forged_gates = gates_factory({"仿真": forged, "综合": synth})
        page_only_pass = all(g["通过"] for g in forged_gates.values())

        green_path = target / f"green_满态信用零_{green['毫秒时间戳']}_{green['轮次']}.txt"
        red_path = target / f"red_信用撒谎_{red['毫秒时间戳']}_{red['轮次']}.txt"
        green_path.write_text(green_text, encoding="utf-8")
        red_path.write_text(red_text, encoding="utf-8")

        # 证据导出后恢复正常末态，页面继续看绿态
        self._last_sim = green
        return {
            "绿态导出": {
                "路径": str(green_path),
                "轮次": green["轮次"],
                "时间": green["时间"],
                "信用": green["末态信用"],
                "满态信用零": all(s["信用"] == 0 for s in green.get("满态快照") or []),
                "门闩全过": all(g["通过"] for g in green_gates.values()),
            },
            "红态导出": {
                "路径": str(red_path),
                "轮次": red["轮次"],
                "时间": red["时间"],
                "信用": red["末态信用"],
                "信用对账通过": bool((red.get("信用对账") or {}).get("通过")),
                "门闩全过": all(g["通过"] for g in red_gates.values()),
                "失败条数": red.get("失败条数"),
            },
            "页面仅改文案": {
                "门闩全过": page_only_pass,
                "说明": "展示字段被篡改不影响按 RTL 节拍计算的信用对账；仍为未过",
            },
            "时间戳可分": green["毫秒时间戳"] != red["毫秒时间戳"] or green["轮次"] != red["轮次"],
        }
