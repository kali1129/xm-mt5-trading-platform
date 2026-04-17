"""MCP server for MT5 terminal control."""

from __future__ import annotations

import base64
import subprocess
import time
from pathlib import Path
from typing import Any

import MetaTrader5 as mt5
from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parents[2]
OUTBOUND = ROOT / "MQL5" / "Files" / "outbound"

mcp = FastMCP("mt5-control")


def _ensure_connected() -> bool:
    if mt5.terminal_info() is not None:
        return True
    return mt5.initialize()


def _run_ps(script: str, timeout: int = 10) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell.exe", "-NonInteractive", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-Command", script],
        capture_output=True, text=True, timeout=timeout
    )


def _run_ps_file(path: str, timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell.exe", "-NonInteractive", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", path],
        capture_output=True, text=True, timeout=timeout
    )


# ---------------------------------------------------------------------------

@mcp.tool()
def mt5_status() -> dict[str, Any]:
    """Terminal status: connected, trade_allowed, account, bridge file count."""
    if not _ensure_connected():
        return {"connected": False, "error": str(mt5.last_error())}
    info = mt5.terminal_info()._asdict()
    acct = mt5.account_info()
    files = list(OUTBOUND.glob("state_*.json")) if OUTBOUND.exists() else []
    latest = max(files, key=lambda p: p.stat().st_mtime).name if files else None
    return {
        "connected": True,
        "trade_allowed": info.get("trade_allowed"),
        "account": {
            "login": acct.login if acct else None,
            "balance": acct.balance if acct else None,
            "equity": acct.equity if acct else None,
            "currency": acct.currency if acct else None,
            "server": acct.server if acct else None,
        },
        "bridge_state_files": len(files),
        "latest_state_file": latest,
    }


@mcp.tool()
def mt5_bridge_status() -> dict[str, Any]:
    """Whether the EA bridge is actively writing state files (< 30 s old)."""
    if not OUTBOUND.exists():
        return {"active": False, "reason": "outbound dir missing"}
    files = sorted(OUTBOUND.glob("state_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return {"active": False, "reason": "no state files", "dir": str(OUTBOUND)}
    age = time.time() - files[0].stat().st_mtime
    return {"active": age < 30, "latest_file": files[0].name,
            "age_seconds": round(age, 1), "total_files": len(files)}


@mcp.tool()
def mt5_window_info() -> dict[str, Any]:
    """Get MT5 window position/size."""
    # Write PS to temp file to avoid quoting issues
    ps_path = str(ROOT / "data" / "_wininfo.ps1")
    ps = r"""
$mt5 = Get-Process | Where-Object {
    $_.MainWindowTitle -like '*MetaTrader*' -or $_.Name -like '*terminal*'
} | Select-Object -First 1
if (-not $mt5) { Write-Output 'NOT_FOUND'; exit }
Add-Type @"
using System; using System.Runtime.InteropServices;
public class WI { [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r); public struct RECT{public int L,T,R,B;} }
"@
$r = New-Object WI+RECT
[WI]::GetWindowRect($mt5.MainWindowHandle, [ref]$r) | Out-Null
Write-Output "HWND=$($mt5.MainWindowHandle) L=$($r.L) T=$($r.T) W=$($r.R-$r.L) H=$($r.B-$r.T) PID=$($mt5.Id)"
"""
    with open(ps_path, "w") as f:
        f.write(ps)
    result = _run_ps_file(ps_path)
    return {"output": result.stdout.strip(), "stderr": result.stderr.strip()[:200]}


@mcp.tool()
def mt5_screenshot() -> dict[str, Any]:
    """Capture MT5 window using PrintWindow (works without focus)."""
    ps_path = str(ROOT / "data" / "_screenshot.ps1")
    ps = r"""
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System; using System.Runtime.InteropServices;
public class PW2 {
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    public struct RECT{public int L,T,R,B;}
}
"@
$mt5 = Get-Process | Where-Object {
    $_.MainWindowTitle -like '*MetaTrader*' -or $_.Name -like '*terminal*'
} | Select-Object -First 1
if (-not $mt5) { Write-Output 'NOT_FOUND'; exit }
[PW2]::ShowWindow($mt5.MainWindowHandle, 9) | Out-Null
$r = New-Object PW2+RECT
[PW2]::GetWindowRect($mt5.MainWindowHandle, [ref]$r) | Out-Null
$w = $r.R - $r.L; $h = $r.B - $r.T
$bmp = New-Object System.Drawing.Bitmap($w, $h)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$dc = $g.GetHdc()
[PW2]::PrintWindow($mt5.MainWindowHandle, $dc, 2) | Out-Null
$g.ReleaseHdc($dc)
$g.Dispose()
$tmp = [System.IO.Path]::GetTempFileName() + ".png"
$bmp.Save($tmp, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()
$bytes = [System.IO.File]::ReadAllBytes($tmp)
Remove-Item $tmp -Force
Write-Output ([Convert]::ToBase64String($bytes))
"""
    with open(ps_path, "w") as f:
        f.write(ps)
    result = _run_ps_file(ps_path, timeout=20)
    if "NOT_FOUND" in result.stdout:
        return {"error": "MT5 window not found"}
    b64 = result.stdout.strip()
    if not b64:
        return {"error": "screenshot failed", "stderr": result.stderr.strip()[:300]}
    return {"image_base64": b64, "format": "png"}


@mcp.tool()
def mt5_click(x: int, y: int, label: str = "") -> dict[str, Any]:
    """Send WM_LBUTTONDOWN/UP directly to MT5 window (no focus needed). x,y are SCREEN coords."""
    ps_path = str(ROOT / "data" / "_click.ps1")
    ps = f"""
$mt5 = Get-Process | Where-Object {{
    $_.MainWindowTitle -like '*MetaTrader*' -or $_.Name -like '*terminal*'
}} | Select-Object -First 1
if (-not $mt5) {{ Write-Output 'NOT_FOUND'; exit }}

Add-Type @"
using System; using System.Runtime.InteropServices;
public class Msg {{
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr h, ref POINT p);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    public struct RECT{{public int L,T,R,B;}}
    public struct POINT{{public int X,Y;}}
    public static void Click(IntPtr hwnd, int screenX, int screenY){{
        ShowWindow(hwnd,9);
        SetForegroundWindow(hwnd);
        var p=new POINT(){{X=screenX,Y=screenY}};
        ScreenToClient(hwnd,ref p);
        IntPtr lp=(IntPtr)((p.Y<<16)|p.X);
        PostMessage(hwnd,0x0201,(IntPtr)0x0001,lp); // WM_LBUTTONDOWN
        System.Threading.Thread.Sleep(80);
        PostMessage(hwnd,0x0202,(IntPtr)0,lp);       // WM_LBUTTONUP
    }}
}}
"@

[Msg]::Click($mt5.MainWindowHandle, {x}, {y})
Start-Sleep -Milliseconds 300
Write-Output "POSTED_CLICK {x},{y} {label}"
"""
    with open(ps_path, "w") as f:
        f.write(ps)
    result = _run_ps_file(ps_path)
    return {"output": result.stdout.strip(), "stderr": result.stderr.strip()[:200]}


@mcp.tool()
def mt5_toggle_autotrading() -> dict[str, Any]:
    """Click the Algo Trading toolbar button via PostMessage."""
    win = mt5_window_info()
    out = win.get("output", "")
    if "NOT_FOUND" in out or not out:
        return {"ok": False, "reason": "MT5 window not found"}
    coords = {}
    for tok in out.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            try:
                coords[k] = int(v)
            except ValueError:
                pass
    win_l = coords.get("L", 1)
    win_t = coords.get("T", 1)
    win_w = coords.get("W", 1298)
    # Algo Trading button: ~455px from left, ~128px from top (for 1298-wide window)
    button_x = win_l + int(win_w * 0.455)
    button_y = win_t + 128
    click_result = mt5_click(button_x, button_y, "AlgoTrading")
    time.sleep(0.8)
    if _ensure_connected():
        trade_allowed = mt5.terminal_info()._asdict().get("trade_allowed")
        return {"ok": True, "trade_allowed": trade_allowed,
                "clicked_at": {"x": button_x, "y": button_y}, "detail": click_result}
    return {"ok": False, "reason": "MT5 disconnected", "detail": click_result}


@mcp.tool()
def mt5_account_info() -> dict[str, Any]:
    """Full account info."""
    if not _ensure_connected():
        return {"error": "not connected"}
    acct = mt5.account_info()
    return acct._asdict() if acct else {"error": str(mt5.last_error())}


@mcp.tool()
def mt5_positions() -> list[dict[str, Any]]:
    """All open positions."""
    if not _ensure_connected():
        return []
    positions = mt5.positions_get()
    return [p._asdict() for p in positions] if positions else []


@mcp.tool()
def mt5_symbol_info(symbol: str = "BTCUSD") -> dict[str, Any]:
    """Symbol info + latest bid/ask."""
    if not _ensure_connected():
        return {"error": "not connected"}
    mt5.symbol_select(symbol, True)
    info = mt5.symbol_info(symbol)
    if info is None:
        return {"error": f"{symbol} not found"}
    d = info._asdict()
    tick = mt5.symbol_info_tick(symbol)
    if tick:
        d["last_bid"] = tick.bid
        d["last_ask"] = tick.ask
    return d


@mcp.tool()
def mt5_latest_rates(symbol: str = "BTCUSD", timeframe: str = "M1", count: int = 3) -> list[dict]:
    """Last N OHLCV bars."""
    if not _ensure_connected():
        return []
    tf_map = {"M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
              "M15": mt5.TIMEFRAME_M15, "H1": mt5.TIMEFRAME_H1}
    tf = tf_map.get(timeframe.upper(), mt5.TIMEFRAME_M1)
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
    if rates is None:
        return []
    return [{"time": int(r["time"]), "open": r["open"], "high": r["high"],
             "low": r["low"], "close": r["close"], "volume": int(r["tick_volume"])}
            for r in rates]


if __name__ == "__main__":
    mcp.run(transport="stdio")
