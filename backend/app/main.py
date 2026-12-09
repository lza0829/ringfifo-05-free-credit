# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .catalog import DRILLS, INSTANCES
from .workspace import RingWorkspace

ROOT = Path(
    os.environ.get("环队目录")
    or os.environ.get("RINGFIFO_ROOT")
    or str(Path(__file__).resolve().parents[2])
)
SIM_MS_LIMIT = float(os.environ.get("仿真耗时上限毫秒") or 15000)
SYNTH_MS_LIMIT = float(os.environ.get("综合耗时上限毫秒") or 20000)

app = FastAPI(title="环队")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ws = RingWorkspace(ROOT)


class DrillBody(BaseModel):
    编号: str = Field(min_length=1)


def _gates(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    extra = extra or {}
    sim = extra.get("仿真") or ws._last_sim
    synth = extra.get("综合") or ws._last_synth
    if sim is None:
        sim = {"通过": False, "失败条数": 1, "耗时毫秒": ws.stats.last_sim_ms}
    if synth is None:
        synth = {"通过": False, "锁存告警": 1, "耗时毫秒": ws.stats.last_synth_ms}

    fail_n = int(extra.get("未过条数", sim.get("失败条数") or 0))
    faults = int(extra.get("进程异常合计", ws.stats.process_faults))
    sim_ms = float(sim.get("耗时毫秒") or 0)
    synth_ms = float(synth.get("耗时毫秒") or 0)
    latch = int(synth.get("锁存告警") or 0)

    credit = sim.get("信用对账") or {}
    credit_ok = bool(credit.get("通过")) and sim.get("信用来源") == "rtl-free-credit"
    four = sim.get("四屏同票") or {}
    four_ok = bool(four.get("通过"))
    snaps = sim.get("满态快照") or []
    snap_ok = bool(snaps) and all(int(s.get("信用", -1)) == 0 for s in snaps)
    rounds = sim.get("轮次统计") or {}

    def _tier_counts(v: dict[str, Any]) -> tuple[int, int]:
        return int(v.get("轮数", 0)), int(v.get("满态附近", 0))

    rounds_ok = bool(rounds) and all(
        _tier_counts(v)[0] >= 3 and _tier_counts(v)[1] >= 5 for v in rounds.values()
    )
    switch_ok = bool(credit.get("切档隔离")) and int(credit.get("切档次数") or 0) > 0

    return {
        "进程异常": {"通过": faults == 0, "实际": faults, "上限": 0, "说明": "仿真/综合不得异常退出；异常保持零不影响信用判定"},
        "仿真对拍": {
            "通过": bool(sim.get("通过")) and fail_n == 0,
            "实际": fail_n,
            "上限": 0,
            "说明": "波形节拍与期望水位/信用须同拍一致",
        },
        "信用对账": {
            "通过": credit_ok,
            "问题条数": len(credit.get("问题") or []),
            "实际": credit.get("问题") or [],
            "说明": "未满时信用不得为零，满时信用必须为零；入队降、出队升、同拍保持",
        },
        "四屏同票": {
            "通过": four_ok,
            "入队席信用": four.get("入队席信用"),
            "水位牌占用": four.get("水位牌占用"),
            "波迹满列": four.get("波迹满列"),
            "摘要信用": four.get("摘要信用"),
            "同轮": four.get("轮次"),
            "说明": "入队席信用、水位牌占用、波迹满列、导出摘要同轮同票；任一反相整票未过",
        },
        "满态信用零": {
            "通过": snap_ok,
            "满态快照": len(snaps),
            "说明": "每轮满态快照的信用必须为零，满写抑制沿与信用归零沿同拍",
        },
        "满半往返": {
            "通过": rounds_ok,
            "轮次": rounds,
            "说明": "浅中深三档各至少三轮满到半满；满态附近每档累计至少五轮",
        },
        "切档隔离": {
            "通过": switch_ok,
            "切档次数": credit.get("切档次数"),
            "说明": "切档后旧档信用账不得串到新档",
        },
        "锁存告警": {
            "通过": latch == 0 and bool(synth.get("通过")),
            "实际": latch,
            "上限": 0,
            "说明": "综合不得推断锁存",
        },
        "仿真耗时": {
            "通过": sim_ms <= SIM_MS_LIMIT,
            "实际毫秒": round(sim_ms, 2),
            "上限毫秒": SIM_MS_LIMIT,
            "说明": "单次仿真耗时",
        },
        "综合耗时": {
            "通过": synth_ms <= SYNTH_MS_LIMIT,
            "实际毫秒": round(synth_ms, 2),
            "上限毫秒": SYNTH_MS_LIMIT,
            "说明": "单次综合耗时",
        },
    }


@app.get("/api/health")
def health():
    return {"状态": "正常", "服务": "环队"}


@app.get("/api/status")
def status():
    tools = ws.tool_status()
    sim = ws._last_sim or {}
    return {
        "仿真次数": ws.stats.sim_count,
        "综合次数": ws.stats.synth_count,
        "演阵次数": ws.stats.drill_count,
        "进程异常": ws.stats.process_faults,
        "实例数": len(INSTANCES),
        "仿真器就绪": tools["仿真器"],
        "综合器就绪": tools["综合器"],
        "信用来源": sim.get("信用来源"),
        "末态信用": sim.get("末态信用"),
        "轮次": sim.get("轮次"),
        "说明": "环队观测台运行中。信用取自 RTL free_credit，四屏同轮同票。",
    }


@app.get("/api/catalog")
def catalog():
    return ws.catalog_view()


@app.get("/api/level")
def level():
    return ws.level_view()


@app.get("/api/wave")
def wave():
    return ws.wave_view()


@app.get("/api/reconcile")
def reconcile():
    return ws.reconcile_view()


@app.post("/api/sim/run")
def sim_run():
    sim = ws.run_sim(label="手动仿真")
    gates = _gates({"仿真": sim})
    return {"仿真": sim, "门槛": gates}


@app.post("/api/sim/liar")
def sim_liar():
    """负例入口：把信用写成常数，验证门闩会红。"""
    sim = ws.run_sim(variant="liar_credit", label="负例信用撒谎")
    gates = _gates({"仿真": sim})
    return {"仿真": sim, "门槛": gates}


@app.post("/api/synth/run")
def synth_run():
    synth = ws.run_synth()
    gates = _gates({"综合": synth})
    return {"综合": synth, "门槛": gates}


@app.get("/api/limits")
def limits():
    return {"门槛": _gates({}), "工具": ws.tool_status()}


@app.get("/api/drills")
def drills():
    return {"演阵": DRILLS}


@app.post("/api/drill/run")
def drill_run(body: DrillBody):
    try:
        row = ws.run_drill(body.编号)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    gates = _gates({"未过条数": 0 if row["核对通过"] else 1})
    return {"结果": row, "门槛": gates}


@app.post("/api/drill/run-all")
def drill_all():
    batch = ws.run_all_drills()
    # 整批前确保综合也跑过，诸门可同轮看
    if ws._last_synth is None:
        ws.run_synth()
    gates = _gates(
        {
            "未过条数": batch["未过条数"],
            "进程异常合计": batch["进程异常合计"],
            "仿真": ws._last_sim,
            "综合": ws._last_synth,
        }
    )
    batch["门槛"] = gates
    batch["整批通过"] = all(g["通过"] for g in gates.values())
    return batch


@app.get("/api/export/summary")
def export_summary():
    if ws._last_sim is None:
        ws.run_sim()
    if ws._last_synth is None:
        ws.run_synth()
    gates = _gates({})
    doc = ws.export_summary(gates)
    doc["门槛"] = gates
    return doc


@app.post("/api/evidence/capture")
def evidence_capture():
    """落盘红/绿两份导出，时间戳可分；并回证只改页面文案不得变绿。"""
    shots = ws.capture_evidence(_gates)
    shots["门槛"] = _gates({})
    return shots
