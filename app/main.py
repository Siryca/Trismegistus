"""应用入口。GUI 与 headless 共用这一处，GUI 相关模块全部延迟 import。

headless 下不得加载 PySide6（M0-9 验收项），所以 app.gui 只在真正需要时才导入。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _ensure_project_root() -> None:
    """允许 `python app/main.py` 直接运行（正常应使用 `python -m app.main`）。"""
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))


def _ensure_utf8_console() -> None:
    """把控制台和标准流统一成 UTF-8。

    Windows 默认代码页是 936（GBK），而我们所有输出都是中文。不处理的话，
    打包后的 exe 在管道/日志里会输出乱码，排查问题时连报错都读不出来。

    窗口化 exe（PyInstaller console=False）没有 stdout/stderr，先补一个
    devnull 流，避免 headless/selftest 分支里的 print 触发异常。
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

    if sys.platform == "win32":
        try:
            import ctypes  # noqa: PLC0415

            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleOutputCP(65001)
            kernel32.SetConsoleCP(65001)
        except Exception:  # noqa: BLE001
            pass

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="Trismegistus",
        description="Spiritron Calculation Engine: Trismegistus — FGO 自动化助手",
    )
    parser.add_argument("--headless", action="store_true", help="不启动 GUI")
    parser.add_argument("--selftest", action="store_true", help="运行自检并退出")
    parser.add_argument("--with-device", action="store_true", help="自检时包含设备连接")
    parser.add_argument("--json", action="store_true", help="自检结果以 JSON 输出")
    parser.add_argument("--task", help="headless 下直接运行指定任务")
    parser.add_argument("--region", default="cn", choices=["cn", "jp", "base"],
                        help="区服资源包，决定 base 之后加载哪一层覆盖")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--diag-dll", action="store_true",
                        help="逐个加载 MaaFramework 的 dll 并打印真实错误（排查打包问题）")
    parser.add_argument(
        "--smart-plan",
        metavar="SCENARIO_JSON",
        help="离线生成智能通关多策略候选方案（无需设备），配合 --smart-strategy / --json",
    )
    parser.add_argument(
        "--smart-strategy",
        default="",
        help="智能通关只生成指定策略：fastest/stable/fewest_turns/low_ops/balanced（可逗号分隔）",
    )
    parser.add_argument(
        "--smart-out",
        default="",
        help="把智能通关报告写入指定 UTF-8 文件（推荐窗口化 exe 重定向输出时使用）",
    )
    return parser


def _diag_dll() -> int:
    """逐个尝试加载 dll，打印 Windows 的真实错误码。

    "Failed to load dynlib/dll" 只说明加载失败，不说明为什么。
    真正有用的信息是 winerror：126=找不到依赖，193=位数不符，127=找不到入口点。
    """
    import ctypes

    import maa

    bin_dir = Path(maa.__file__).parent / "bin"
    print(f"maa 包: {Path(maa.__file__).parent}")
    print(f"bin 目录: {bin_dir}  存在={bin_dir.is_dir()}")
    if not bin_dir.is_dir():
        return 1

    # 不能用 ctypes.WinDLL：PyInstaller 在 pyimod03_ctypes.py 里把原始异常吞掉了，
    # 只抛一句 "Failed to load dynlib/dll"，winerror 永远是 None。
    # 直接调 kernel32.LoadLibraryExW，再用 GetLastError 拿真实原因：
    #   126 ERROR_MOD_NOT_FOUND   依赖缺失
    #   127 ERROR_PROC_NOT_FOUND  依赖版本不对，找不到导出函数
    #   193 ERROR_BAD_EXE_FORMAT  位数不符
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LoadLibraryExW.restype = ctypes.c_void_p
    kernel32.LoadLibraryExW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32]
    load_altered = 0x00000008  # LOAD_WITH_ALTERED_SEARCH_PATH

    order = ["MaaUtils.dll", "opencv_world4_maa.dll", "onnxruntime_maa.dll",
             "MaaAgentClient.dll", "MaaAdbControlUnit.dll", "MaaFramework.dll"]
    failed = 0
    for name in order:
        path = bin_dir / name
        if not path.is_file():
            print(f"  {name:<26} 文件不存在")
            failed += 1
            continue
        handle = kernel32.LoadLibraryExW(str(path), None, load_altered)
        err = ctypes.get_last_error()
        if handle:
            print(f"  {name:<26} OK  ({path.stat().st_size} B)")
        else:
            print(f"  {name:<26} FAIL GetLastError={err}")
            failed += 1
    print(f"\n失败 {failed} 个")
    return 0 if failed == 0 else 1


def _run_smart_plan(
    scenario_path: str,
    strategy_text: str = "",
    as_json: bool = False,
    output_path: str = "",
) -> int:
    """离线智能通关规划 CLI（不加载 Qt/ADB/MaaFW，可打包后直接运行）。

    窗口化 PyInstaller exe 的 stdout 在部分 PowerShell 捕获方式下不可靠，
    因此提供 ``output_path``（``--smart-out``）直接写 UTF-8 报告文件。
    """
    import json

    from agent.smart import SmartScenario, Strategy, format_report, plan_candidates

    path = Path(scenario_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        from agent.smart.roster import looks_like_roster  # noqa: PLC0415

        if not looks_like_roster(raw):
            scenario = SmartScenario.from_dict(raw)
        else:
            scenario = None
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"读取智能通关场景失败: {exc}", file=sys.stderr)
        return 2

    strategies: list[Strategy] = []
    for piece in str(strategy_text or "").replace("，", ",").split(","):
        text = piece.strip().lower()
        if not text:
            continue
        try:
            strategies.append(Strategy(text))
        except ValueError:
            print(f"未知智能通关策略: {piece!r}", file=sys.stderr)
            return 2

    if scenario is None:
        # 自动编队输入（含 members 不含 party）：粗筛 top-K 编队并逐队精算。
        from agent.smart.roster import (  # noqa: PLC0415
            SmartRoster,
            format_roster_report,
            plan_roster,
        )

        try:
            roster = SmartRoster.from_dict(raw)
        except ValueError as exc:
            print(f"读取智能通关从者池失败: {exc}", file=sys.stderr)
            return 2
        roster_report = plan_roster(roster, strategies=tuple(strategies) or None)
        roster_text = (
            json.dumps(roster_report.to_dict(), ensure_ascii=False, indent=2)
            if as_json
            else format_roster_report(roster_report)
        )
        if output_path:
            try:
                Path(output_path).write_text(roster_text + "\n", encoding="utf-8")
            except OSError as exc:
                print(f"写入智能通关报告失败: {exc}", file=sys.stderr)
                return 2
        else:
            try:
                print(roster_text)
            except OSError as exc:
                print(f"输出智能通关报告失败（请改用 --smart-out）: {exc}", file=sys.stderr)
                return 2
        return 0 if roster_report.options else 1

    report = plan_candidates(scenario, strategies=tuple(strategies) or None)
    text = (
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
        if as_json
        else format_report(report)
    )
    if output_path:
        try:
            Path(output_path).write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"写入智能通关报告失败: {exc}", file=sys.stderr)
            return 2
    else:
        try:
            print(text)
        except OSError as exc:
            print(f"输出智能通关报告失败（请改用 --smart-out）: {exc}", file=sys.stderr)
            return 2
    return 0 if report.candidates else 1


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_console()
    args = build_parser().parse_args(argv)

    if args.smart_plan:
        return _run_smart_plan(
            args.smart_plan, args.smart_strategy, args.json, args.smart_out
        )

    from agent.infra.logging import setup
    from agent.infra.paths import paths as get_paths

    app = get_paths()
    setup(log_dir=app.logs if app.userdata.exists() or app.userdata.parent.exists() else None)

    # 旧客户端留下的热更包版本可能低于当前 exe 内置资源基线；启动时先清掉，
    # 避免旧 pipeline 覆盖新版流程（例如 12-12 热更覆盖 12-13 内置 05_main.json）。
    try:
        from agent.update.resource_update import cleanup_stale_hot_overlay  # noqa: PLC0415

        cleanup_stale_hot_overlay(app.hot, app.root / "update" / "manifest.json", data_root=app.data)
    except Exception:  # noqa: BLE001 - 清理失败不阻塞启动
        pass

    if args.diag_dll:
        return _diag_dll()

    if args.selftest:
        from app.selftest import run

        return run(with_device=args.with_device, as_json=args.json)

    if args.headless:
        from app.headless import run_headless

        return run_headless(task=args.task, region=args.region)

    if args.task:
        # 有任务但没声明 headless：按 headless 处理，避免误开窗口
        from app.headless import run_headless

        return run_headless(task=args.task, region=args.region)

    from app.gui import run_gui

    return run_gui()


if __name__ == "__main__":
    _ensure_project_root()
    raise SystemExit(main())
