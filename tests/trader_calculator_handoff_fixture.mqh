// Offline terminal boundary. All four transport methods record to the private
// script sandbox. No trade library or external DLL is linked to this fixture.
string fxSymbol="USDJPY.a", fxComment="";
long fxLogin=222;
ulong fxTicket=0;
int fxSends=0,fxMods=0,fxDigits=3;
ENUM_ORDER_TYPE fxType=ORDER_TYPE_BUY;
double fxVolume=0,fxEntry=0,fxSL=0,fxTP=0,fxEma=159.301,fxPoint=0.001,fxBid=159.500,fxAsk=159.501,fxTickValue=0.94;
datetime fxExpiry=0,fxBar=D'2026.12.08 12:00';
void Trace(string event){
 int h=FileOpen("trace.txt",FILE_READ|FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ);
 FileSeek(h,0,SEEK_END);
 FileWriteString(h,StringFormat("%s|%d|%d|%I64u|%.2f|%.5f|%.5f|%.5f\r\n",event,fxSends,fxMods,fxTicket,fxVolume,fxEntry,fxSL,fxTP));FileClose(h);
}
class FixtureTrade {
public:
 bool Record(ENUM_ORDER_TYPE type,double volume,string symbol,double price,double sl,double tp,datetime expires,string comment){
   if(symbol!=fxSymbol || volume<=0) return false;
   fxSends++; fxTicket=100+fxSends; fxType=type; fxVolume=volume; fxEntry=price;
   fxSL=sl;fxTP=tp;fxExpiry=expires;fxComment=comment;Trace(EnumToString(type));
   if(FileIsExist("uncertain") || (FileIsExist("market-closed") && !FileIsExist("contradict"))){fxTicket=0;return false;}
   return true;
 }
 bool Buy(double v,string s,double price,double sl,double tp,string c){return Record(ORDER_TYPE_BUY,v,s,fxAsk,sl,tp,0,c);}
 bool Sell(double v,string s,double price,double sl,double tp,string c){return Record(ORDER_TYPE_SELL,v,s,fxBid,sl,tp,0,c);}
 bool BuyLimit(double v,double e,string s,double sl,double tp,ENUM_ORDER_TYPE_TIME t,datetime exp,string c){return Record(ORDER_TYPE_BUY_LIMIT,v,s,e,sl,tp,exp,c);}
 bool SellLimit(double v,double e,string s,double sl,double tp,ENUM_ORDER_TYPE_TIME t,datetime exp,string c){return Record(ORDER_TYPE_SELL_LIMIT,v,s,e,sl,tp,exp,c);}
 bool OrderDelete(ulong ticket){Trace("UNEXPECTED_DELETE");return false;}
 bool OrderModify(ulong ticket,double e,double sl,double tp,ENUM_ORDER_TYPE_TIME t,datetime exp,double trigger){
   if(ticket!=fxTicket || exp!=fxExpiry)return false;
   fxMods++;fxEntry=e;fxSL=sl;fxTP=tp;Trace("MODIFY");return true;
 }
 uint ResultRetcode(){return FileIsExist("market-closed")?TRADE_RETCODE_MARKET_CLOSED:
                             FileIsExist("uncertain")?TRADE_RETCODE_TIMEOUT:TRADE_RETCODE_PLACED;}
 ulong ResultOrder(){return FileIsExist("market-closed")?0:fxTicket;}
 ulong ResultDeal(){return 0;}
 string ResultRetcodeDescription(){return FileIsExist("market-closed")?"market closed":"fixture";}
 void SetDeviationInPoints(int points){}
 void SetExpertMagicNumber(int magic){}
};
FixtureTrade trade;
long ShellExecuteW(long hwnd,string op,string f,string args,string dir,int show){return 0;}
uint GetFileAttributesW(string path){return 0;}
uint GetCurrentProcessId(){return 77;}
long GetCurrentProcess(){return 0;}
bool GetProcessTimes(long h,long &creation,long &exitTime,long &kernel,long &user){creation=777;return true;}
long FxAccountInfoInteger(ENUM_ACCOUNT_INFO_INTEGER p){
 if(p==ACCOUNT_LOGIN)return fxLogin;
 if(p==ACCOUNT_TRADE_MODE)return ACCOUNT_TRADE_MODE_DEMO;
 return p==ACCOUNT_TRADE_ALLOWED || p==ACCOUNT_TRADE_EXPERT;
}
long FxChartID(){return 133865157991002925;}
string FxAccountInfoString(ENUM_ACCOUNT_INFO_STRING p){return p==ACCOUNT_SERVER?"Pepperstone-Fixture":p==ACCOUNT_CURRENCY?"AUD":"Pepperstone";}
long FxTerminalInfoInteger(ENUM_TERMINAL_INFO_INTEGER p){return p==TERMINAL_CONNECTED || p==TERMINAL_TRADE_ALLOWED;}
long FxMQLInfoInteger(ENUM_MQL_INFO_INTEGER p){return p==MQL_TRADE_ALLOWED;}
bool FxSymbolSelect(string s,bool b){return s==fxSymbol;}
bool FxSymbolInfoTick(string s,MqlTick &q){q.bid=fxBid;q.ask=fxAsk;q.time=TimeGMT();return s==fxSymbol;}
double FxSymbolInfoDouble(string s,ENUM_SYMBOL_INFO_DOUBLE p){
 switch(p){case SYMBOL_ASK:return fxAsk;case SYMBOL_BID:return fxBid;case SYMBOL_TRADE_TICK_VALUE:return fxTickValue;
 case SYMBOL_TRADE_TICK_SIZE:case SYMBOL_POINT:return fxPoint;case SYMBOL_VOLUME_MIN:case SYMBOL_VOLUME_STEP:return 0.01;
 case SYMBOL_VOLUME_MAX:return 100;default:return 0;}
}
long FxSymbolInfoInteger(string s,ENUM_SYMBOL_INFO_INTEGER p){
 if(p==SYMBOL_DIGITS)return fxDigits;
 if(p==SYMBOL_TRADE_CALC_MODE)return SYMBOL_CALC_MODE_FOREX;
 if(p==SYMBOL_TRADE_MODE)return SYMBOL_TRADE_MODE_FULL;
 return 0;
}
bool FxSymbolInfoInteger(string s,ENUM_SYMBOL_INFO_INTEGER p,long &out){out=FxSymbolInfoInteger(s,p);return s==fxSymbol;}
bool FxOrderCalcProfit(ENUM_ORDER_TYPE side,string sym,double lots,double entry,double close,double &out){
 out=(side==ORDER_TYPE_BUY?1:-1)*(close-entry)*fxTickValue/fxPoint*lots;return true;
}
// The offline chart has no broker bar history. Both fixture endpoints are
// horizontal, so their actual chart-object price is the value at either bar.
double FxObjectGetValueByTime(long chart,string name,datetime t,int line){
 double a=ObjectGetDouble(chart,name,OBJPROP_PRICE,0);
 double b=ObjectGetDouble(chart,name,OBJPROP_PRICE,1);
 return a==b?a:0;
}
int FxOrdersTotal(){return fxTicket>0 && !FileIsExist("accepted-unobservable") &&
   (fxType==ORDER_TYPE_BUY_LIMIT || fxType==ORDER_TYPE_SELL_LIMIT)?1:0;}
bool FxOrderSelect(ulong t){return t!=0 && t==fxTicket && FxOrdersTotal()>0;}
ulong FxOrderGetTicket(int i){return i==0 && FxOrdersTotal()>0?fxTicket:0;}
double FxOrderGetDouble(ENUM_ORDER_PROPERTY_DOUBLE p){return p==ORDER_PRICE_OPEN?fxEntry:p==ORDER_SL?fxSL:p==ORDER_TP?fxTP:fxVolume;}
string FxOrderGetString(ENUM_ORDER_PROPERTY_STRING p){return p==ORDER_SYMBOL?fxSymbol:fxComment;}
long FxOrderGetInteger(ENUM_ORDER_PROPERTY_INTEGER p){
 switch(p){case ORDER_TYPE:return fxType;case ORDER_STATE:return ORDER_STATE_PLACED;case ORDER_MAGIC:return 91001;
 case ORDER_TIME_EXPIRATION:return fxExpiry;case ORDER_TYPE_TIME:return fxExpiry?ORDER_TIME_SPECIFIED:ORDER_TIME_GTC;default:return 0;}
}
bool FxHistoryOrderSelect(ulong ticket){return ticket!=0 && ticket<=(ulong)(100+fxSends) &&
   !FileIsExist("accepted-unobservable") && !FxOrderSelect(ticket);}
string FxHistoryOrderGetString(ulong ticket,ENUM_ORDER_PROPERTY_STRING p){return FxOrderGetString(p);}
long FxHistoryOrderGetInteger(ulong ticket,ENUM_ORDER_PROPERTY_INTEGER p){
 return p==ORDER_STATE && (fxType==ORDER_TYPE_BUY || fxType==ORDER_TYPE_SELL)?ORDER_STATE_FILLED:FxOrderGetInteger(p);
}
bool FxHistorySelect(datetime from,datetime through){return !FileIsExist("history-offline");}
int FxHistoryOrdersTotal(){return FileIsExist("history-unreadable")?1:0;}
ulong FxHistoryOrderGetTicket(int i){return 0;}
int FxHistoryDealsTotal(){return 0;}
bool FxFileMove(string src,int srcFlag,string dest,int destFlag){
 if((StringFind(dest,".outcome.")>=0 && FileIsExist("outcome-write-fails")) ||
    (StringFind(dest,".result.json")>=0 && FileIsExist("result-write-fails"))) return false;
 return FileMove(src,srcFlag,dest,destFlag);
}
bool FxFileDelete(string path,int flag){
 if(StringFind(path,".in-flight")>=0 && FileIsExist("release-fails"))return false;
 return FileDelete(path,flag);
}
datetime FxiTime(string s,ENUM_TIMEFRAMES tf,int shift){return fxBar-shift*300;}
double FxiClose(string s,ENUM_TIMEFRAMES tf,int shift){return 159.400;}
int FxiMA(string s,ENUM_TIMEFRAMES tf,int period,int shift,ENUM_MA_METHOD method,ENUM_APPLIED_PRICE price){return period;}
int FxCopyBuffer(int handle,int buffer,int shift,int count,double &values[]){
 if(handle!=13)return -1;
 ArrayResize(values,1); values[0]=fxEma;return 1;
}
