"""Run Trader's lifecycle codec and desktop arm on a broker-disconnected MT5 copy."""
import subprocess
import shutil
from pathlib import Path

import pytest


def test_native_trendline_lifecycle_recovery(tmp_path):
    terminal = Path(r"C:\Program Files\Pepperstone MetaTrader 5")
    if not (terminal / "MetaEditor64.exe").is_file():
        pytest.skip("Pepperstone MetaEditor is required for native MQL execution")
    ea = (Path(__file__).resolve().parents[1] / "mt5-clone/MQL5/Experts/Trader.mq5").read_text(encoding="utf-8-sig")

    def section(start, end):
        return ea[ea.index(start):ea.index(end, ea.index(start))]

    # Real MQL file APIs, lock, compare-and-set, calendar conversion and desktop handler.
    # Redirect FILE_COMMON to the isolated script sandbox. Account and transport
    # observability are fixture doubles. The fixture contains no trading API call.
    program = section("struct TrendlineLifecycleRecord", "// The fingerprint scopes") + r"""
const long TRENDLINE_ARM_GENERATION_MAX=999999999;
const int MagicNumber=91001, TL_BUY_LIMIT=0,Direction=0;
bool EnforceOneTradeAtATime=true,g_lastPendingAcceptanceMismatch=false,g_lastPendingBrokerAttempted=false;
ulong g_ticket=0;
string g_trendName="";
int sends=0;
string TrendlineLifecycleFingerprint(){return "OfflineFixture";}
string TrendlineLifecycleStateFile(){return "native-record.txt";}
string TrendlineOrderComment(long gen){return "TLOfflineFixture:"+(string)gen;}
string TrendlineLifecycleGlobalKey(){return "OfflineFixtureGeneration";}
struct DesktopTraderResult{string outcome,reason,orderComment;uint retcode;ulong ticket;};
void SetDesktopResult(DesktopTraderResult &r,string o,string why,uint rc=0,ulong t=0)
{r.outcome=o;r.reason=why;r.ticket=t;r.retcode=rc;}
bool ResolveDesktopTrendline(string &n,string &why){n="M5 Trendline 58619";return true;}
bool SaveDesktopActiveTrendline(string n,string &why){return true;}
bool TraderControlAccountMatches(){return true;}
bool FixtureConnected(int property){return property==TERMINAL_CONNECTED;}
bool FindAnyPendingLimitForEA(ulong &ticket){ticket=g_ticket;return g_ticket!=0;}
bool FixturePosition(string symbol){return false;}
int CountTrendlinePendingIdentity(const TrendlineLifecycleRecord &r,ulong &t){t=g_ticket;return g_ticket>0?1:0;}
bool FixtureHistorySelect(datetime start,datetime end){return true;}
int FixtureHistoryTotal(){return 0;}
bool DefiniteDesktopRejection(uint rc){return rc==TRADE_RETCODE_MARKET_CLOSED;}
void ResetTrendlinePlacementMetadata(){g_lastPendingBrokerAttempted=false;}
bool PlacePendingTrendlineGeneration(long gen){++sends;g_lastPendingBrokerAttempted=true;g_ticket=123;return true;}
class FakeTrade{
public:
 uint ResultRetcode(){return TRADE_RETCODE_PLACED;}
 ulong ResultOrder(){return g_ticket;}
 ulong ResultDeal(){return 0;}
 string ResultRetcodeDescription(){return "intercepted";}
};
FakeTrade trade;
bool FixtureOrder(ulong t){return t>0 && t==g_ticket;}
long FixtureExpiration(int property){return (long)D'2026.12.01 12:34:56';}
void MaintainTrendlineLifecycle(string source,bool allowArm){}
"""
    program += section("bool AcquireTrendlineLifecycleLock(", "bool TrendlineArmGenerationIsValid(")
    program += section("void ClearTrendlineLifecycleRecord(", "void LogTrendlineLifecycle(")
    program += section("bool PersistTrendlineLifecycleRecord(", "bool IsTrendlinePendingIdentity(")
    program += section("bool CanConsumeLegacyPreflight(", "void CancelExactTrendlineLifecyclePending(").replace(
        "TerminalInfoInteger(", "FixtureConnected(").replace("HistorySelect(", "FixtureHistorySelect(").replace("HistoryOrdersTotal()", "FixtureHistoryTotal()")
    program += section("void ExecuteDesktopTrendline(", "string PlanAccountMode(").replace(
        "TerminalInfoInteger(", "FixtureConnected(").replace("PositionSelect(", "FixturePosition(").replace(
        "OrderSelect(", "FixtureOrder(").replace("OrderGetInteger(", "FixtureExpiration(")
    program = program.replace("FILE_COMMON", "0")
    program += r"""
void Put(string text){
 int h=FileOpen(TrendlineLifecycleStateFile(),FILE_WRITE|FILE_TXT|FILE_ANSI);
 FileWriteString(h,text);FileClose(h);
}
string Get(){
 int h=FileOpen(TrendlineLifecycleStateFile(),FILE_READ|FILE_TXT|FILE_ANSI);
 string text=FileReadString(h);FileClose(h);return text;
}
string Test(){
 datetime zero=0,later=D'2026.12.01 12:34:56';
 string pre="TraderTLV3|OfflineFixture|1|1|1|0|0|",end="|2|TLOfflineFixture:1";
 DesktopTraderResult r;
 string why="";
 TrendlineLifecycleRecord rec;
 Put(pre+"2026.02.31 00:00:00"+end);
 ExecuteDesktopTrendline(r);if(r.outcome!="blocked"||StringFind(r.reason,"expiration")<0||sends!=0)return "corrupt";
 Put("TraderTLV3|OtherFixture|1|1|1|0|0|0"+end);
 ExecuteDesktopTrendline(r);if(r.outcome!="blocked"||sends!=0)return "foreign";
 Put(pre+"0"+end);
 ExecuteDesktopTrendline(r);if(r.outcome!="blocked"||sends!=0)return "uncertain reservation";
 Put(pre+(string)zero+end);
 if(!ReadTrendlineLifecycleRecord(rec,why)||!rec.legacyPreflight||rec.expiration!=0)return "legacy epoch";
 ExecuteDesktopTrendline(r);
 if(r.outcome!="accepted"||sends!=1||r.ticket!=123||g_trendName!="M5 Trendline 58619")return "recovery: "+r.reason;
 if(!ReadTrendlineLifecycleRecord(rec,why)||rec.generation!=2||!rec.working||rec.ticket!=123||rec.expiration!=later)return "post-send: "+why;
 if(StringFind(Get(),"|123|1796128496|")<0)return "numeric encoding";
 ExecuteDesktopTrendline(r);if(r.outcome!="blocked"||sends!=1)return "duplicate";
 Put("TraderTLV3|OfflineFixture|2|2|1|0|123|"+(string)later+"|2|TLOfflineFixture:2");
 if(!ReadTrendlineLifecycleRecord(rec,why)||rec.expiration!=later||rec.ticket!=123||rec.legacyPreflight)return "legacy real expiry";
 return "PASS|"+(string)zero+"|"+(string)later+"|ticket=123|generation=2|sends=1";
}
void OnStart(){
 string answer=Test();int h=FileOpen("native-result.txt",FILE_WRITE|FILE_TXT|FILE_ANSI);
 FileWriteString(h,answer);FileClose(h);TerminalClose(StringFind(answer,"PASS|")==0 ? 0 : 1);
}
"""
    scripts = tmp_path / "MQL5/Scripts"
    scripts.mkdir(parents=True)
    source = scripts / "LifecycleFixture.mq5"
    source.write_text(program, encoding="utf-8")
    compiler = subprocess.run([str(terminal/"MetaEditor64.exe"), "/compile:"+str(source), "/log"], timeout=60)
    log = source.with_suffix(".log").read_text(encoding="utf-16")
    print("NATIVE_SCRIPT_COMPILE_EXIT", compiler.returncode, log.splitlines()[-1])
    assert "0 errors, 0 warnings" in log, log[-3500:]
    assert source.with_suffix(".ex5").stat().st_size
    shutil.copyfile(terminal/"terminal64.exe", tmp_path/"terminal64.exe")
    symbols = Path("Bases/Default/Symbols")
    (tmp_path/symbols).mkdir(parents=True)
    for name in ("symbols-0.dat", "selected-0.dat"):
        shutil.copyfile(terminal/symbols/name, tmp_path/symbols/name)
    config = tmp_path/"offline.ini"
    config.write_text("[Common]\nLogin=0\nServer=127.0.0.1:1\nAutoConfiguration=false\nProxyEnable=1\n"
                      "ProxyType=2\nProxyServer=127.0.0.1:1\nKeepPrivate=0\nNewsEnable=0\n"
                      "[Experts]\nEnabled=0\nAllowLiveTrading=0\nAllowDllImport=0\n"
                      "[StartUp]\nSymbol=EURUSD\nPeriod=M5\nScript=LifecycleFixture\nShutdownTerminal=0\n", encoding="utf-16")
    child = subprocess.run([str(tmp_path/"terminal64.exe"), "/portable", "/skipupdate", "/config:"+str(config)],
                           cwd=tmp_path, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
    result = (tmp_path/"MQL5/Files/native-result.txt").read_text()
    print("NATIVE_MT5_EXIT",child.returncode,result)
    assert child.returncode == 0 and result == "PASS|1970.01.01 00:00:00|2026.12.01 12:34:56|ticket=123|generation=2|sends=1"
