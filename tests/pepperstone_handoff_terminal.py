"""Run the production plan reader, command dispatcher and handlers in a private MT5 script."""
from contextlib import contextmanager
from pathlib import Path
import json
import re
import shutil
import subprocess
import time


def wait_until(read, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = read()
            if value:
                return value
        except (OSError, ValueError, IndexError):
            pass
        time.sleep(.04)
    raise AssertionError(f"Offline Trader did not publish {read!r} within {seconds}s")


@contextmanager
def offline_trader(root, repo, *, source_override=None, nzdusd=False):
    install = Path(r"C:\Program Files\Pepperstone MetaTrader 5")
    files = root / "MQL5/Files"
    scripts = root / "MQL5/Scripts"
    files.mkdir(parents=True)
    scripts.mkdir()
    boundary = Path(__file__).with_name("trader_calculator_handoff_fixture.mqh").read_text()
    source = source_override or (repo / "mt5-clone/MQL5/Experts/Trader.mq5").read_text(encoding="utf-8-sig")
    source = source[source.index("// -------------------- Strategy selection"):]
    # Keep real file serialization, digest, chart objects, lifecycle and order
    # preparation. Substitute the isolated account, broker properties and transport.
    imports = re.findall(r"\b(?:double|long|int|bool|string|ulong|datetime)\s+Fx(\w+)\(", boundary)
    names = {key: "Fx" + key for key in imports}
    names.update({key: "Unused" + key for key in ("OnInit", "OnDeinit", "OnTick", "OnChartEvent", "OnTimer")})
    names.update({"FILE_COMMON": "0", "_Symbol": "fxSymbol", "_Point": "fxPoint", "_Digits": "fxDigits"})
    source = re.sub(r"\b(?:" + "|".join(map(re.escape, names)) + r")\b", lambda m: names[m[0]], source)
    assert "#import" not in source and "#include" not in source and "OrderSend(" not in source
    driver = r"""
void OnStart(){
 LoadManualInputs(activeSettings);
 CONFIGURE_SYMBOL
 g_traderControlAccountLogin=fxLogin;g_traderControlAccountServer=FxAccountInfoString(ACCOUNT_SERVER);
 g_traderControlInstanceId=TraderControlInstanceId();g_traderControlOwnerId=TraderControlOwnerId();
 g_traderControlAttachment="1234-1";g_traderControlTerminalPid=77;g_traderControlTerminalCreationTime=777;
 g_traderControlReady=true;
 ObjectCreate(0,"Fixture Named Line",OBJ_TREND,0,fxBar-300,159.32,fxBar+300,159.32);
 ObjectCreate(0,"H1 Trendline 51997",OBJ_TREND,0,fxBar-300,0.53808,fxBar+300,0.53808);
 ObjectCreate(0,"Wrong Line",OBJ_TREND,0,fxBar-300,159.34,fxBar+300,159.34);
 ObjectSetInteger(0,"Wrong Line",OBJPROP_SELECTED,true);
 ulong deadline=GetTickCount64()+180000;
 while(!IsStopped() && GetTickCount64()<deadline){
    if(FileIsExist("finish")){TerminalClose(0);return;}
    if(FileIsExist("settle")){
      fxTicket=0;g_ticket=0;
      MaintainDesktopEmaOrder();
      FileDelete("settle");
    }
    if(FileIsExist("advance")){
       fxBar+=300;fxEma+=0.01;MaintainDesktopEmaOrder();FileDelete("advance");
    }
    if(FileIsExist("reconnect-ema")){
       SaveEmaReconnectHandoff();
       LoadManualInputs(activeSettings);activePlanId="";activePlanHash="";hTrend=INVALID_HANDLE;
       g_portablePresetActionActivated=RestoreEmaReconnectHandoff((long)GlobalVariableGet("TCA."+g_traderControlOwnerId)+1);
       if(!g_portablePresetActionActivated || InitializeEmaBounce()!=INIT_SUCCEEDED){TerminalClose(3);return;}
       FileDelete("reconnect-ema");
    }
    if(FileIsExist("reattach")){
       LoadManualInputs(activeSettings);handoffSeen=false;offeredReason="";offeredId="";offeredHash="";
       offeredContext="";offeredAction="";activePlanId="";activePlanHash="";g_trendName="";
       g_portablePresetActionActivated=false;
       g_traderControlAttachment=g_traderControlAttachment=="1234-1"?"2345-2":"3456-3";
       FileDelete("reattach");
    }
    fxLogin=FileIsExist("switch")?333:222;
    RECONCILE_ACTION
    int guard=INVALID_HANDLE,plan=ReadOfferedPlan(guard);
    WriteDesktopTraderStatus();
    HandleDesktopTraderCommand();
    if(plan!=INVALID_HANDLE)FileClose(plan);
    if(guard!=INVALID_HANDLE)FileClose(guard);
    Sleep(80);
 }
 TerminalClose(1);
}
"""
    driver = driver.replace("RECONCILE_ACTION",
                            "RefreshDesktopReconciliation();" if "void RefreshDesktopReconciliation(" in source else "")
    driver = driver.replace("CONFIGURE_SYMBOL", (
        'fxSymbol="NZDUSD.a";fxPoint=0.00001;fxDigits=5;fxBid=0.53818;fxAsk=0.53832;fxTickValue=1.53;'
        if nzdusd else ""
    ))
    script = scripts / "Handoff.mq5"
    script.write_text("#property strict\n" + boundary + source + driver, encoding="utf-8")
    compiler = subprocess.run([str(install/"MetaEditor64.exe"), "/compile:"+str(script), "/log"], timeout=90)
    log = script.with_suffix(".log").read_text(encoding="utf-16")
    print("PRIVATE_HANDOFF_COMPILER", compiler.returncode, log.splitlines()[-1])
    assert "0 errors, 0 warnings" in log, "\n".join(line for line in log.splitlines() if "error" in line or "warning" in line)
    assert script.with_suffix(".ex5").stat().st_size > 0
    shutil.copyfile(install/"terminal64.exe", root/"terminal64.exe")
    symbols = Path("Bases/Default/Symbols")
    (root/symbols).mkdir(parents=True)
    for name in ("symbols-0.dat", "selected-0.dat"):
        shutil.copyfile(install/symbols/name, root/symbols/name)
    config = root/"offline.ini"
    config.write_text("[Common]\nLogin=0\nServer=127.0.0.1:1\nAutoConfiguration=false\nProxyEnable=1\n"
                      "ProxyType=2\nProxyServer=127.0.0.1:1\nKeepPrivate=0\nNewsEnable=0\n"
                      "[Experts]\nEnabled=0\nAllowLiveTrading=0\nAllowDllImport=0\n"
                      "[StartUp]\nSymbol=EURUSD\nPeriod=M5\nScript=Handoff\nShutdownTerminal=0\n", encoding="utf-16")
    proc = subprocess.Popen([str(root/"terminal64.exe"), "/portable", "/skipupdate", "/config:"+str(config)],
                            cwd=root, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        status_path = wait_until(lambda: next(iter(files.glob("TraderControl.v1.*.status.json")), None), 40)
        status = wait_until(lambda: json.loads(status_path.read_bytes()))
        yield files, status
    finally:
        (files/"finish").touch()
        try:
            exit_code = proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=10)
            raise
        print("PRIVATE_HANDOFF_TERMINAL_EXIT", exit_code)
        assert exit_code == 0
