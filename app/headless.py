"""无界面运行入口。

两种用法：
    --headless                 探测设备 → 连接 → 截图 → 打印诊断信息（M0a 验证路径）
    --headless --task <name>   加载资源并执行指定任务
"""

from __future__ import annotations

import time
from pathlib import Path

from agent.device.controller import MaaDevice
from agent.device.probe import probe_default_device
from agent.infra.errors import DeviceError
from agent.infra.paths import paths as get_paths
from agent.infra.logging import get_logger

log = get_logger("headless")


def _diagnose() -> int:
    """M0a 冒烟：探测 → 连接 → 截图 → 报告。"""
    app = get_paths()
    app.ensure_userdata()

    print("== 设备探测 ==")
    info = probe_default_device()
    if info is None:
        print("未发现可用设备。请启动 MuMu 12 或雷电 9 后重试。")
        return 6
    print(f"  {info.label}  {info.address}")
    print(f"  adb: {info.adb_path}")

    print("\n== 连接 ==")
    device = MaaDevice(info)
    try:
        device.connect()
    except DeviceError as exc:
        print(f"  失败: {exc}")
        return 6
    print("  已连接")

    print("\n== 截图 ==")
    try:
        image = device.screencap()
        height, width = image.shape[:2]
    except DeviceError as exc:
        print(f"  失败: {exc}")
        return 6

    ratio = width / height if height else 0
    orientation = "横屏" if width > height else "竖屏"
    print(f"  {width}x{height}  {orientation}  宽高比 {ratio:.3f}")
    if not (1.70 <= ratio <= 1.85):
        print("  ⚠ 不是 16:9，FGO 需要横屏 16:9（推荐 1280x720）")

    try:
        ms = device.benchmark_screencap(rounds=5)
        print(f"  单帧耗时 {ms:.0f} ms")
        if ms > 200:
            print("  ⚠ 超过 200ms，将使用兼容模式（放宽动作间隔）")
    except DeviceError as exc:
        print(f"  测速失败: {exc}")

    shot_dir = app.logs / "shots"
    shot_dir.mkdir(parents=True, exist_ok=True)
    target = shot_dir / f"diag-{time.strftime('%Y%m%d-%H%M%S')}.png"
    try:
        import cv2  # noqa: PLC0415

        cv2.imwrite(str(target), image)
        print(f"\n  截图已保存: {target}")
    except Exception as exc:  # noqa: BLE001
        print(f"  截图保存失败: {exc}")

    print("\nM0a 冒烟通过。")
    return 0


def _run_task(task: str, region: str = "cn") -> int:
    """加载资源并执行任务。"""
    from maa.resource import Resource  # noqa: PLC0415
    from maa.tasker import Tasker  # noqa: PLC0415
    from maa.define import LoggingLevelEnum  # noqa: PLC0415

    # 与桌面客户端共用同一份「资源包加载顺序」（base → 区服 → 热更 base → 热更区服）：
    # 顺序即覆盖优先级，后加载者覆盖同名文件；必须显式指定区服，不能把 jp 也带上。
    from app.client import ordered_resource_packs  # noqa: PLC0415

    app = get_paths()
    info = probe_default_device()
    if info is None:
        print("未发现可用设备")
        return 6

    device = MaaDevice(info)
    device.connect()

    # MaaFW 自己的日志必须落盘：任务失败时 job.status 只有 succeeded/failed，
    # 真正原因（节点没命中、控制器掉线、pipeline 解析失败）只在 maa.log 里。
    maa_log = app.logs / "maa"
    try:
        Tasker.set_log_dir(maa_log)
        Tasker.set_stdout_level(LoggingLevelEnum.Info)
    except Exception as exc:  # noqa: BLE001 日志配置失败不应阻断任务
        log.warning("配置 MaaFW 日志失败: %s", exc)

    resource = Resource()
    packs = ordered_resource_packs(app.resource, region, overlay_root=app.hot_resource)
    if not packs:
        print(f"没有可加载的资源包: {app.resource}")
        return 3
    for pack in packs:
        job = resource.post_bundle(str(pack)).wait()
        if not getattr(job.status, "succeeded", False):
            print(f"资源加载失败: {pack} -> {job.status}")
            return 3
        print(f"资源已加载: {pack.name}")

    # 注册战斗引擎 Custom Action（识别出战从者 + 自动战斗）。
    # 出战从者映射是「本场战斗」临时状态，任务开始时清空，避免跨场串用。
    from agent.custom import context as battle_ctx  # noqa: PLC0415
    from agent.custom import register_all  # noqa: PLC0415

    battle_ctx.clear_servant_map()
    # 页面回退（page_gate）的计数与失败标记按任务清零，避免上一次的残留影响本场
    battle_ctx.clear_page_recover()
    battle_ctx.clear_page_gate()
    battle_ctx.clear_continuous_state()
    battle_ctx.clear_stop_request()
    register_all(resource)

    tasker = Tasker()
    tasker.bind(resource, device.controller)
    # 每日任务按 config/daily.json 的「运行次数」（1~99）重复执行：每次 post_task
    # 都是一轮完整流程（归位 → 进本 → 选关/补体力 → 助战 → 战斗 → 收尾回主界面），
    # 任一轮失败即停止，不再继续后续轮次。其它任务 runs_for_entry 恒为 1。
    # 魔神柱战配置勾选「无限次数」时不限轮次，循环到手动停止（Ctrl+C）或某轮失败。
    from agent.flow.daily_config import runs_for_entry  # noqa: PLC0415
    from agent.flow.demon_pillar_config import (  # noqa: PLC0415
        TASK_ENTRY as DEMON_TASK_ENTRY,
        is_infinite_for_entry,
    )

    infinite = is_infinite_for_entry(task)
    if infinite:
        round_no = 0
        while True:
            round_no += 1
            print(f"任务 {task}: 无限运行第 {round_no} 次（手动停止或失败结束）")
            # 无限运行每轮都准备接续下一轮：胜利后选「连续出击」停在助战页，
            # 下一轮入口直接接管；AP 不足时收尾器会关闭弹窗回首页由下一轮补体力。
            battle_ctx.set_continuous_next(True)
            battle_ctx.clear_stop_request()
            try:
                job = tasker.post_task(task).wait()
            except KeyboardInterrupt:
                print(f"\n任务 {task}: 已手动中断（完成 {round_no - 1} 轮）")
                try:
                    tasker.post_stop()
                except Exception as exc:  # noqa: BLE001
                    log.warning("停止任务失败: %s", exc)
                return 130
            ok = bool(getattr(job.status, "succeeded", False))
            if not ok:
                print(
                    f"任务 {task}: 无限运行第 {round_no} 次失败"
                    f"（完成 {round_no - 1} 轮；MaaFW 日志: {maa_log}）"
                )
                return 1

    times = runs_for_entry(task)
    ok = True
    failed_at = 0
    for index in range(1, times + 1):
        if times > 1:
            print(f"任务 {task}: 第 {index}/{times} 次")
        # 魔神柱运行次数 > 1：非最终轮胜利后自动连续出击，下一轮入口直接
        # 从助战选择页继续；最后一轮走普通收尾回终端首页。
        battle_ctx.set_continuous_next(
            task == DEMON_TASK_ENTRY and index < times
        )
        battle_ctx.clear_stop_request()
        job = tasker.post_task(task).wait()
        ok = bool(getattr(job.status, "succeeded", False))
        if not ok:
            failed_at = index
            break
    if ok:
        suffix = f"（共 {times} 次）" if times > 1 else ""
        print(f"任务 {task}: 成功{suffix}")
    else:
        suffix = f"第 {failed_at}/{times} 次" if times > 1 else ""
        print(f"任务 {task}: {suffix}失败（MaaFW 日志: {maa_log}）")
    return 0 if ok else 1


def run_headless(task: str | None = None, region: str = "cn") -> int:
    app = get_paths()
    app.ensure_userdata()
    if task:
        return _run_task(task, region)
    return _diagnose()
