#property strict
#property description "Trader EA: trendline/standard limits, EMA bounce, and token-gated one-shot standard market execution. SL/TP accept legacy MT5 points or validated portable price distances, with optional AutoTP NetRR."
#property version   "2.63"

#include <Trade/Trade.mqh>
CTrade trade;

#import "shell32.dll"
long ShellExecuteW(long hwnd, string operation, string file, string parameters, string directory, int show_cmd);
#import

#import "kernel32.dll"
uint GetFileAttributesW(string file_name);
uint GetCurrentProcessId();
long GetCurrentProcess();
bool GetProcessTimes(long process_handle,
                     long &creation_time,
                     long &exit_time,
                     long &kernel_time,
                     long &user_time);
#import

// -------------------- Strategy selection --------------------
enum StrategyMode
{
   STRAT_TRENDLINE_LIMIT = 0,
   STRAT_EMA_BOUNCE      = 1,
   STRAT_STANDARD_LIMIT  = 2,
   STRAT_STANDARD_MARKET = 3
};

input group "Strategy"
input StrategyMode Strategy = STRAT_TRENDLINE_LIMIT;
input bool         OrdersEnabled = true; // master on/off switch (in Inputs)
input bool         UsePriceDistanceInputs = false;
input string       PresetAccountType = ""; // LTT export identity; blank retains legacy portable presets.
input string       DistanceSymbol = "";
input double       SL_PriceDistance = 0.0;
input double       TP_PriceDistance = 0.0;

input group "Desktop Trader Controls"
input bool   UseDesktopTraderControls       = true;
input bool   LaunchDesktopTraderWindow      = true;
input string PythonExecutable               = "C:\\Users\\User\\miniconda3\\python.exe";
input string TraderControlWindowScriptPath  = "C:\\GPT\\CODEX-master\\mt5-clone\\trader_control_window.py";
input int    TraderControlWindowRefreshMs   = 250;

// -------------------- Inputs (risk model) --------------------
input group "Risk (account currency)"
input double RiskAUD_Target           = 10.0;
input double RiskAUD_Min              = 10.0;
input double RiskAUD_Max              = 12.0;
input bool   IncludeCommissionInRisk  = true;
input double CommissionPerLotPerSide  = 3.50;
input int    RiskSlippageBufferPoints = 50;
input int    SlippagePoints           = 10;
input bool   AutoFitRiskSlippageBuffer = false;

// -------------------- Inputs (shared: DISTANCES, in MT5 POINTS) --------------------
input group "Stops & Targets (points)"
input int    SL_DistancePoints        = 200;
input bool   AutoTP_NetRR_Enabled      = true;
input double NetRR_Target              = 2.0;
input int    AutoTP_SafetyPoints       = 0;
input int    TP_DistancePoints         = 400;

// Legacy point inputs remain supported. Portable calculator presets use price distances.

// -------------------- Inputs (Trendline strategy only) --------------------
input group "Trendline strategy (Trendline Limit)"
enum TL_Direction { TL_BUY_LIMIT=0, TL_SELL_LIMIT=1 };
input TL_Direction Direction           = TL_BUY_LIMIT;
input string       TrendlineObjectName = "";     // Named trendline to trade; the object remains unchanged after a cycle.
input bool         RequireNamedTrendline = false; // Calculator preset: never substitute a selected object.
input long         TrendlineArmGeneration = 0;    // Set a new positive integer to arm/re-arm this unchanged named trendline once.
input int          PendingCancelAfterMinutes  = -1; // -1: Trendline GTC, other limits 60 min. 0: GTC. Positive: explicit minutes.

// -------------------- Inputs (Standard limit strategy only) --------------------
input group "Standard limit strategy"
enum StandardLimitDirection { STD_BUY_LIMIT=0, STD_SELL_LIMIT=1 };
input StandardLimitDirection StandardLimitSide = STD_BUY_LIMIT;
input double StandardLimitEntryPrice = 0.0;

// -------------------- Inputs (Standard one-shot market strategy only) --------------------
input group "Standard market strategy (one-shot)"
enum StandardMarketDirection { STD_MARKET_BUY=0, STD_MARKET_SELL=1 };
input StandardMarketDirection StandardMarketSide = STD_MARKET_BUY;
input string StandardMarketExecutionToken = "";

// -------------------- Inputs (EMA bounce strategy only) --------------------
input group "EMA bounce strategy (derived from Backtest)"
input bool   UseDualEMA       = true;
input int    FastEMAPeriod    = 9;
input int    SlowEMAPeriod    = 20;
input int    TrendEMAPeriod   = 20;
input double EmaEntryOffsetPoints = 0; // MT5 points towards the approaching price
enum EmaBounceReference
{
   EMA_BOUNCE_FAST = 0, // Fast EMA
   EMA_BOUNCE_SLOW = 1  // Slow EMA
};
input EmaBounceReference BounceReferenceEMA = EMA_BOUNCE_SLOW; // Dual-EMA mode only; single-EMA mode always uses TrendEMAPeriod.
input bool   Debug            = false;

// -------------------- Orders housekeeping --------------------
input group "Orders"
input int    MagicNumber              = 91001;
input bool   EnforceOneTradeAtATime   = true;

// -------------------- Pepperstone spread export --------------------
input group "Pepperstone Spread Export"
input bool   EnablePepperstoneSpreadExport = true;
input int    PepperstoneSpreadExportIntervalSeconds = 30;
input string PepperstoneSpreadExportSymbols = "";
input string PepperstoneSpreadExportPath = "C:\\GPT\\CODEX-master\\mt5-clone\\pepperstone_spreads_latest.json";

// Runtime values start from Inputs. Only a consumed, explicitly clicked plan may replace them.
struct DesktopPlanSettings
{
   StrategyMode vStrategy;
   string vTrendlineObjectName;
   long vTrendlineArmGeneration;
   bool vRequireNamedTrendline;
   TL_Direction vDirection;
   bool vUseDualEMA;
   int vTrendEMAPeriod;
   double vEmaEntryOffsetPoints;
   double vRiskAUD_Target;
   double vRiskAUD_Min;
   double vRiskAUD_Max;
   bool vIncludeCommissionInRisk;
   double vCommissionPerLotPerSide;
   int vRiskSlippageBufferPoints;
   int vSlippagePoints;
   bool vAutoFitRiskSlippageBuffer;
   bool vUsePriceDistanceInputs;
   string vPresetAccountType;
   string vDistanceSymbol;
   double vSL_PriceDistance;
   double vTP_PriceDistance;
   int vSL_DistancePoints;
   bool vAutoTP_NetRR_Enabled;
   int vAutoTP_SafetyPoints;
   double vNetRR_Target;
   int vTP_DistancePoints;
   StandardLimitDirection vStandardLimitSide;
   double vStandardLimitEntryPrice;
   StandardMarketDirection vStandardMarketSide;
   string vStandardMarketExecutionToken;
   bool vEnforceOneTradeAtATime;
};
DesktopPlanSettings activeSettings, offeredSettings;
void LoadManualInputs(DesktopPlanSettings &s)
{
   s.vStrategy = Strategy;
   s.vTrendlineObjectName = TrendlineObjectName;
   s.vTrendlineArmGeneration = TrendlineArmGeneration;
   s.vRequireNamedTrendline = RequireNamedTrendline;
   s.vDirection = Direction;
   s.vUseDualEMA = UseDualEMA;
   s.vTrendEMAPeriod = TrendEMAPeriod;
   s.vEmaEntryOffsetPoints = EmaEntryOffsetPoints;
   s.vRiskAUD_Target = RiskAUD_Target;
   s.vRiskAUD_Min = RiskAUD_Min;
   s.vRiskAUD_Max = RiskAUD_Max;
   s.vIncludeCommissionInRisk = IncludeCommissionInRisk;
   s.vCommissionPerLotPerSide = CommissionPerLotPerSide;
   s.vRiskSlippageBufferPoints = RiskSlippageBufferPoints;
   s.vSlippagePoints = SlippagePoints;
   s.vAutoFitRiskSlippageBuffer = AutoFitRiskSlippageBuffer;
   s.vUsePriceDistanceInputs = UsePriceDistanceInputs;
   s.vPresetAccountType = PresetAccountType;
   s.vDistanceSymbol = DistanceSymbol;
   s.vSL_PriceDistance = SL_PriceDistance;
   s.vTP_PriceDistance = TP_PriceDistance;
   s.vSL_DistancePoints = SL_DistancePoints;
   s.vAutoTP_NetRR_Enabled = AutoTP_NetRR_Enabled;
   s.vAutoTP_SafetyPoints = AutoTP_SafetyPoints;
   s.vNetRR_Target = NetRR_Target;
   s.vTP_DistancePoints = TP_DistancePoints;
   s.vStandardLimitSide = StandardLimitSide;
   s.vStandardLimitEntryPrice = StandardLimitEntryPrice;
   s.vStandardMarketSide = StandardMarketSide;
   s.vStandardMarketExecutionToken = StandardMarketExecutionToken;
   s.vEnforceOneTradeAtATime = EnforceOneTradeAtATime;
}
#define Strategy activeSettings.vStrategy
#define TrendlineObjectName activeSettings.vTrendlineObjectName
#define TrendlineArmGeneration activeSettings.vTrendlineArmGeneration
#define RequireNamedTrendline activeSettings.vRequireNamedTrendline
#define Direction activeSettings.vDirection
#define UseDualEMA activeSettings.vUseDualEMA
#define TrendEMAPeriod activeSettings.vTrendEMAPeriod
#define EmaEntryOffsetPoints activeSettings.vEmaEntryOffsetPoints
#define RiskAUD_Target activeSettings.vRiskAUD_Target
#define RiskAUD_Min activeSettings.vRiskAUD_Min
#define RiskAUD_Max activeSettings.vRiskAUD_Max
#define IncludeCommissionInRisk activeSettings.vIncludeCommissionInRisk
#define CommissionPerLotPerSide activeSettings.vCommissionPerLotPerSide
#define RiskSlippageBufferPoints activeSettings.vRiskSlippageBufferPoints
#define SlippagePoints activeSettings.vSlippagePoints
#define AutoFitRiskSlippageBuffer activeSettings.vAutoFitRiskSlippageBuffer
#define UsePriceDistanceInputs activeSettings.vUsePriceDistanceInputs
#define PresetAccountType activeSettings.vPresetAccountType
#define DistanceSymbol activeSettings.vDistanceSymbol
#define SL_PriceDistance activeSettings.vSL_PriceDistance
#define TP_PriceDistance activeSettings.vTP_PriceDistance
#define SL_DistancePoints activeSettings.vSL_DistancePoints
#define AutoTP_NetRR_Enabled activeSettings.vAutoTP_NetRR_Enabled
#define AutoTP_SafetyPoints activeSettings.vAutoTP_SafetyPoints
#define NetRR_Target activeSettings.vNetRR_Target
#define TP_DistancePoints activeSettings.vTP_DistancePoints
#define StandardLimitSide activeSettings.vStandardLimitSide
#define StandardLimitEntryPrice activeSettings.vStandardLimitEntryPrice
#define StandardMarketSide activeSettings.vStandardMarketSide
#define StandardMarketExecutionToken activeSettings.vStandardMarketExecutionToken
#define EnforceOneTradeAtATime activeSettings.vEnforceOneTradeAtATime

string offeredId="", offeredAction="", offeredContext="", offeredReason="", offeredHash="";
string activePlanId="", activePlanHash="";
bool handoffSeen=false;

// -------------------- Internals --------------------
string   g_trendName    = "";
ulong    g_ticket       = 0;
datetime g_lastBarTime  = 0;
datetime g_armStartTime = 0;
datetime g_expireAt     = 0;
bool     g_wasInPosition = false;
datetime g_lastPepperstoneSpreadExport = 0;
int      g_lastPepperstoneSpreadExportSymbolCount = 0;
bool     g_marketExecutionHandled = false;
bool     g_standardLimitStructuralBlock = false;
bool     g_standardLimitAcceptanceMismatch = false;
bool     g_standardLimitPlacementConfirmed = false;
bool     g_standardLimitExpired = false;
int      g_standardLimitAttemptCount = 0;
datetime g_standardLimitNextAttemptAt = 0;
string   g_standardLimitLastReason = "";
bool     g_lastPendingFailureStructural = false;
bool     g_lastPendingAcceptanceMismatch = false;
bool     g_lastPendingBrokerAttempted = false;
const string STANDARD_MARKET_EXECUTE_BUTTON = "TraderExecuteStandardMarket";
string   g_trendlineLifecycleStatus = "";
bool     g_trendlineTrackingFailed = false;
string   g_traderControlInstanceId = "";
string   g_traderControlOwnerId = "";
string   g_traderControlAttachment = "";
ulong    g_traderControlAccountObserved = 0;
long     g_traderControlAccountLogin = 0;
string   g_traderControlAccountServer = "";
uint     g_traderControlTerminalPid = 0;
long     g_traderControlTerminalCreationTime = 0;
bool     g_traderControlReady = false;
string   g_traderControlReason = "Desktop controls are initializing.";
datetime g_portablePresetInitializedAt = 0;
bool     g_portablePresetActionActivated = false;
// Keeps the lifecycle comment within common MT5 broker comment limits.
const long TRENDLINE_ARM_GENERATION_MAX = 999999999;
const int  TRADER_CONTROL_PROTOCOL_VERSION = 1;
const int  TRADER_CONTROL_COMMAND_MAX_AGE_SECONDS = 15;
const int  TRADER_CONTROL_STATUS_FRESH_SECONDS = 5;
const int  TRADER_CONTROL_SW_SHOWMINNOACTIVE = 7;
const uint TRADER_CONTROL_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF;
const uint TRADER_CONTROL_FILE_ATTRIBUTE_DIRECTORY = 0x00000010;

void RefreshStandardMarketExecuteButton()
{
   ObjectDelete(0, STANDARD_MARKET_EXECUTE_BUTTON);
   if(UseDesktopTraderControls) return;
   if(Strategy != STRAT_STANDARD_MARKET) return;
   ObjectCreate(0, STANDARD_MARKET_EXECUTE_BUTTON, OBJ_BUTTON, 0, 0, 0);
   ObjectSetInteger(0, STANDARD_MARKET_EXECUTE_BUTTON, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, STANDARD_MARKET_EXECUTE_BUTTON, OBJPROP_XDISTANCE, 12);
   ObjectSetInteger(0, STANDARD_MARKET_EXECUTE_BUTTON, OBJPROP_YDISTANCE, 22);
   ObjectSetInteger(0, STANDARD_MARKET_EXECUTE_BUTTON, OBJPROP_XSIZE, 260);
   ObjectSetInteger(0, STANDARD_MARKET_EXECUTE_BUTTON, OBJPROP_YSIZE, 26);
   ObjectSetString(0, STANDARD_MARKET_EXECUTE_BUTTON, OBJPROP_TEXT,
                   "EXECUTE " + string(StandardMarketSide == STD_MARKET_BUY ? "BUY" : "SELL") + " " + _Symbol + " | acct " + IntegerToString((long)AccountInfoInteger(ACCOUNT_LOGIN)));
}

const int STANDARD_LIMIT_MAX_ATTEMPTS = 6;
const int STANDARD_LIMIT_MAX_BACKOFF_SECONDS = 30;

// EMA handles
int hFast  = INVALID_HANDLE;
int hSlow  = INVALID_HANDLE;
int hTrend = INVALID_HANDLE;

string EA_COMMENT = "Trader";
string EA_VERSION = "2.63";

void Dbg(const string msg){ if(Debug) Print(EA_COMMENT, ": ", msg); }
bool PlaceOrReplacePendingLimitAtEntry(const bool isBuyLimit,
                                       const double rawEntry,
                                       const bool allowReplace,
                                       const string orderComment,
                                       string &why);
bool IsTradePlacementAccepted(const uint retcode);
bool IsTransientPendingRetcode(const uint retcode);
bool IsDefinitePendingRejectionRetcode(const uint retcode);
bool StandardLimitShouldBeActive();
string TrendlineOrderComment(const long generation);

bool IsNewBar()
{
   datetime t = iTime(_Symbol, _Period, 0);
   if(t == 0) return false;
   if(t != g_lastBarTime){ g_lastBarTime = t; return true; }
   return false;
}

double NormalizePrice(double p)
{
   int digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   return NormalizeDouble(p, digits);
}

double NormalizeVolume(double vol)
{
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if(step <= 0) step = 0.01;

   double steps = MathFloor(vol / step);
   double v = steps * step;
   if(v < vmin) v = vmin;
   if(v > vmax) v = vmax;

   int digits = (int)MathRound(-MathLog10(step));
   if(digits < 0) digits = 2;
   return NormalizeDouble(v, digits);
}

int PointsPerPip()
{
   int digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   if(digits == 5 || digits == 3) return 10;
   return 1;
}

bool CalcRiskFor1Lot(double stopPoints, double &lossPerLotAUD)
{
   double tickValue = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double tickSize  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(tickValue <= 0 || tickSize <= 0 || _Point <= 0) return false;

   double valuePerPoint = tickValue * (_Point / tickSize);
   lossPerLotAUD = stopPoints * valuePerPoint;
   return (lossPerLotAUD > 0);
}

// -------------------- Trendline helpers --------------------
bool TrendlineExists(const string name)
{
   if(name == "") return false;
   if(ObjectFind(0, name) < 0) return false;
   long t = ObjectGetInteger(0, name, OBJPROP_TYPE);
   return (t == OBJ_TREND);
}

double GetTrendlinePriceAtTime(const string name, datetime t)
{
   return ObjectGetValueByTime(0, name, t, 0);
}

string CompactDistanceSymbol(string value)
{
   StringToUpper(value);
   StringReplace(value, "_", "");
   StringReplace(value, "/", "");
   return value;
}

bool DistanceSymbolMatchesChart(string &why)
{
   string expected = DistanceSymbol;
   string chart = _Symbol;
   StringTrimLeft(expected);
   StringTrimRight(expected);
   StringTrimLeft(chart);
   StringTrimRight(chart);
   StringToUpper(expected);
   StringToUpper(chart);
   if(expected == "") { why = "DistanceSymbol is required in price-distance mode."; return false; }
   if(CompactDistanceSymbol(chart) == CompactDistanceSymbol(expected)) { why = ""; return true; }

   // Broker suffixes are accepted only after an exact canonical pair and an explicit delimiter.
   string compactExpected = CompactDistanceSymbol(expected);
   int chartLength = StringLen(chart);
   int suffixAt = -1;
   for(int i = 0; i < chartLength; i++)
   {
      ushort ch = StringGetCharacter(chart, i);
      if(ch == '.' || ch == '-' || ch == '#' || ch == '_') { suffixAt = i; break; }
   }
   if(suffixAt > 0 && CompactDistanceSymbol(StringSubstr(chart, 0, suffixAt)) == compactExpected)
   {
      string suffix = StringSubstr(chart, suffixAt + 1);
      if(StringLen(suffix) > 0)
      {
         bool suffixValid = true;
         for(int j = 0; j < StringLen(suffix); j++)
         {
            ushort ch = StringGetCharacter(suffix, j);
            if(!((ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9'))) { suffixValid = false; break; }
         }
         if(suffixValid) { why = ""; return true; }
      }
   }
   why = "Price-distance preset symbol " + DistanceSymbol + " does not match chart symbol " + _Symbol + ".";
   return false;
}

bool DistanceUnitsAreWhole(double value, double step, double &unitsOut)
{
   if(!MathIsValidNumber(value) || !MathIsValidNumber(step) || value <= 0.0 || step <= 0.0) return false;
   double units = value / step;
   double nearest = MathRound(units);
   double tolerance = MathMax(1e-8, MathAbs(nearest) * 1e-12);
   if(MathAbs(units - nearest) > tolerance) return false;
   unitsOut = nearest;
   return true;
}

bool ValidatePriceDistance(double priceDistance, double &pointCount, string &why)
{
   if(!DistanceSymbolMatchesChart(why)) return false;
   if(!MathIsValidNumber(priceDistance) || priceDistance <= 0.0)
   { why = "Price distance must be finite and greater than zero."; return false; }
   double point = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   double tradeTickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(point <= 0.0 || tradeTickSize <= 0.0)
   { why = "Broker SYMBOL_POINT or SYMBOL_TRADE_TICK_SIZE is unavailable."; return false; }
   double points = 0.0;
   double tradeTicks = 0.0;
   if(!DistanceUnitsAreWhole(priceDistance, point, points) || points < 1.0 || points > 2147483647.0)
   { why = "Price distance is not representable as an in-range whole SYMBOL_POINT count."; return false; }
   if(!DistanceUnitsAreWhole(priceDistance, tradeTickSize, tradeTicks) || tradeTicks < 1.0)
   { why = "Price distance is not representable on SYMBOL_TRADE_TICK_SIZE."; return false; }
   pointCount = points;
   return true;
}

bool PriceLevelIsOnTradeGrid(double price, string &why)
{
   double tradeTickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double unusedUnits = 0.0;
   if(!MathIsValidNumber(price) || price <= 0.0 || (!DistanceUnitsAreWhole(price, tradeTickSize, unusedUnits) || !DistanceUnitsAreWhole(price, _Point, unusedUnits)))
   { why = "Entry or final price level is not representable on both broker point and trade tick grids."; return false; }
   return true;
}

bool BrokerMinimumDistancePoints(long &points, string &why, bool initialLimit=false)
{
   long stops=0, freeze=0;
   if(!SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL, stops) || stops<0)
   { why="Broker stops level unavailable."; return false; }
   if(initialLimit) { points=stops; return true; }
   if(!SymbolInfoInteger(_Symbol, SYMBOL_TRADE_FREEZE_LEVEL, freeze) || freeze<0)
   { why="Broker stops/freeze metadata unavailable."; return false; }
   points=(stops>freeze ? stops : freeze);
   return true;
}

bool BrokerDistanceAtLeast(const double distance, const long points)
{
   // Compare in the symbol's decimal point units, avoiding a repeating ratio.
   return _Point>0.0 && NormalizeDouble(distance/_Point, 8)>=(double)points;
}

bool BuildSLFromDistance(double entry, bool isBuy, double &slOut, string &why, bool initialLimit=false)
{
   double slDist = 0.0;
   if(UsePriceDistanceInputs)
   {
      double stopPoints = 0.0;
      if(!ValidatePriceDistance(SL_PriceDistance, stopPoints, why)) return false;
      if(!PriceLevelIsOnTradeGrid(entry, why)) return false;
      slDist = SL_PriceDistance;
   }
   else
   {
      if(SL_DistancePoints <= 0){ why = "SL_DistancePoints must be > 0."; return false; }
      slDist = (double)SL_DistancePoints * _Point;
   }
   double rawSL = isBuy ? (entry - slDist) : (entry + slDist);
   slOut = NormalizePrice(rawSL);
   if(UsePriceDistanceInputs)
   {
      double gridTolerance = MathMax(SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE) * 1e-7, 1e-12);
      if(!PriceLevelIsOnTradeGrid(slOut, why) || MathAbs(MathAbs(entry - slOut) - slDist) > gridTolerance)
      { if(why == "") why = "Normalized stop would change the requested price distance."; return false; }
   }

   long requiredPoints=0;
   if(!BrokerMinimumDistancePoints(requiredPoints, why, initialLimit)) return false;
   double pointUnits=0.0;
   if(!PriceLevelIsOnTradeGrid(entry, why) || !PriceLevelIsOnTradeGrid(slOut, why) ||
      !DistanceUnitsAreWhole(slDist, _Point, pointUnits) || pointUnits>2147483647.0 ||
      !(isBuy ? slOut<entry : slOut>entry))
   { why="SL distance/side is invalid on broker point and trade grids."; return false; }
   if(!BrokerDistanceAtLeast(MathAbs(entry-slOut), requiredPoints))
   { why = "SL distance "+DoubleToString(MathAbs(entry-slOut)/_Point,2)+" points; minimum "+IntegerToString(requiredPoints)+" points."; return false; }

   why = "";
   return true;
}

bool BuildTPManualFromDistance(double entry, bool isBuy, double &tpOut, string &why)
{
   double tpDist = 0.0;
   if(UsePriceDistanceInputs)
   {
      double targetPoints = 0.0;
      if(!ValidatePriceDistance(TP_PriceDistance, targetPoints, why)) return false;
      if(!PriceLevelIsOnTradeGrid(entry, why)) return false;
      tpDist = TP_PriceDistance;
   }
   else
   {
      if(TP_DistancePoints <= 0){ why = "TP_DistancePoints must be > 0 (or enable AutoTP)."; return false; }
      tpDist = (double)TP_DistancePoints * _Point;
   }
   double rawTP = isBuy ? (entry + tpDist) : (entry - tpDist);
   tpOut = NormalizePrice(rawTP);
   if(UsePriceDistanceInputs)
   {
      double gridTolerance = MathMax(SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE) * 1e-7, 1e-12);
      if(!PriceLevelIsOnTradeGrid(tpOut, why) || MathAbs(MathAbs(entry - tpOut) - tpDist) > gridTolerance)
      { if(why == "") why = "Normalized target would change the requested price distance."; return false; }
   }

   int stopsLevel = (int)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL);
   if(stopsLevel > 0 && MathAbs(entry - tpOut) < stopsLevel * _Point)
   { why = "TP too close to entry for broker stops-level."; return false; }

   why = "";
   return true;
}

// Canonical shortest round-trip decimal, then integer HALF_UP at money boundaries.
// Native sizing/cap and executable prices retain their original full-precision doubles.
bool AutoTPDecimalParts(const double value, long &numerator, long &denominator, string &why)
{
   const long maximum=9223372036854775807;
   if(!MathIsValidNumber(value) || value<0.0)
   { why="AutoTP decimal money must be finite and nonnegative."; return false; }
   string text="";
   for(int precision=1;precision<=17;precision++)
   {
      string candidate=StringFormat("%."+IntegerToString(precision)+"g",value);
      if(StringToDouble(candidate)==value) { text=candidate; break; }
   }
   if(text=="") { why="AutoTP decimal representation unavailable."; return false; }
   StringToLower(text);
   int exponentAt=StringFind(text,"e"), exponent=0;
   if(exponentAt>=0)
   {
      exponent=(int)StringToInteger(StringSubstr(text,exponentAt+1));
      text=StringSubstr(text,0,exponentAt);
   }
   int decimalAt=StringFind(text,".");
   int places=(decimalAt>=0 ? StringLen(text)-decimalAt-1 : 0)-exponent;
   StringReplace(text,".","");
   while(StringLen(text)>1 && StringSubstr(text,0,1)=="0") text=StringSubstr(text,1);
   if(StringLen(text)>17) { why="AutoTP decimal numerator range unsupported."; return false; }
   numerator=StringToInteger(text); denominator=1;
   if(numerator<0) { why="AutoTP decimal numerator is invalid."; return false; }
   if(numerator==0) return true;
   while(places>0)
   {
      if(denominator>maximum/10) { why="AutoTP decimal precision unsupported."; return false; }
      denominator*=10; places--;
   }
   while(places<0)
   {
      if(numerator>maximum/10) { why="AutoTP decimal range unsupported."; return false; }
      numerator*=10; places++;
   }
   long a=numerator,b=denominator;
   while(b!=0) { long remainder=a%b; a=b; b=remainder; }
   numerator/=a; denominator/=a;
   return true;
}

bool AutoTPAUDCents(const double value, long &cents, string &why)
{
   long numerator=0,denominator=1;
   if(!AutoTPDecimalParts(value,numerator,denominator,why)) return false;
   const long maximum=9223372036854775807;
   if(numerator>(maximum-denominator/2)/100)
   { why="AutoTP AUD-cent range unsupported."; return false; }
   cents=(numerator*100+denominator/2)/denominator;
   return true;
}

bool IsPortableFXDistanceSymbol()
{
   string text=DistanceSymbol;
   StringTrimLeft(text); StringTrimRight(text); StringToUpper(text);
   int secondAt=3;
   if(StringLen(text)>3 && (StringGetCharacter(text,3)=='_' || StringGetCharacter(text,3)=='/')) secondAt=4;
   int end=secondAt+3;
   if(StringLen(text)<end) return false;
   string currencies="|AUD|USD|GBP|EUR|JPY|NZD|CAD|CHF|NOK|SEK|DKK|SGD|HKD|CNH|ZAR|MXN|TRY|PLN|HUF|CZK|THB|";
   string base=StringSubstr(text,0,3),profit=StringSubstr(text,secondAt,3);
   if(base==profit || StringFind(currencies,"|"+base+"|")<0 || StringFind(currencies,"|"+profit+"|")<0) return false;
   if(StringLen(text)==end) return true;
   ushort delimiter=StringGetCharacter(text,end);
   if(delimiter!='.' && delimiter!='_' && delimiter!='-' && delimiter!='#') return false;
   if(StringLen(text)==end+1) return false;
   for(int i=end+1;i<StringLen(text);i++)
   {
      ushort ch=StringGetCharacter(text,i);
      if(!((ch>='A' && ch<='Z') || (ch>='0' && ch<='9'))) return false;
   }
   return true;
}

bool ResolveStandardFXPreset(bool &standardFx,string &why)
{
   standardFx=false;
   string pricing=PresetAccountType;
   StringTrimLeft(pricing); StringTrimRight(pricing); StringToLower(pricing);
   if(pricing!="" && pricing!="standard" && pricing!="razor")
   { why="Conflicting preset: PresetAccountType must be standard, razor or legacy blank."; return false; }
   if(pricing=="standard")
   {
      if(!UsePriceDistanceInputs || CommissionPerLotPerSide!=0.0 || !IsPortableFXDistanceSymbol())
      {
         why="Conflicting Standard FX preset: PresetAccountType=standard requires UsePriceDistanceInputs=true, CommissionPerLotPerSide=0 and an FX DistanceSymbol; loaded portable="+
             (UsePriceDistanceInputs ? "true" : "false")+", commission="+DoubleToString(CommissionPerLotPerSide,8)+", DistanceSymbol="+DistanceSymbol;
         return false;
      }
      standardFx=true; return true;
   }
   // Existing 2.52/2.53 exports have no marker: validated portable zero-fee FX inputs identify them.
   standardFx=(pricing=="" && UsePriceDistanceInputs && CommissionPerLotPerSide==0.0 && IsPortableFXDistanceSymbol());
   return true;
}

bool ComputeAutoTP_NetRR(double entry, bool isBuy, double vol, double riskRoundedAUD, double riskBufferedAUD,
                         double &tpOut, int &tpPointsOut, double &effNetRR, string &why, bool market=false, bool initialLimit=false)
{
   if(vol <= 0){ why="Invalid volume for AutoTP."; return false; }
   if(NetRR_Target <= 0){ why="NetRR_Target must be > 0."; return false; }

   // Portable zero-commission Standard FX: price-valid SL distance x R is authoritative.
   // OrderCalcProfit is a current account-currency estimate, never a price/cash equality gate.
   bool standardFx=false;
   if(!ResolveStandardFXPreset(standardFx,why)) return false;
   long calculationMode=0;
   bool modeKnown=SymbolInfoInteger(_Symbol,SYMBOL_TRADE_CALC_MODE,calculationMode);
   Print(EA_COMMENT,": AutoTP selector PresetAccountType=",PresetAccountType,
         " portable=",UsePriceDistanceInputs ? "true" : "false",
         " commission=",DoubleToString(CommissionPerLotPerSide,8)," DistanceSymbol=",DistanceSymbol,
         " calculation_mode=",modeKnown ? IntegerToString(calculationMode) : "unavailable",
         " standard_price_target=",standardFx ? "true" : "false");
   if(standardFx)
   {
      if(!MathIsValidNumber(NetRR_Target) || AutoTP_SafetyPoints!=0)
      { why="Invalid Standard FX Net R or nonzero TP cushion."; return false; }
      double stopPoints=0.0,targetPoints=0.0;
      if(!ValidatePriceDistance(SL_PriceDistance,stopPoints,why)) return false;
      double distance=SL_PriceDistance*NetRR_Target;
      if(!ValidatePriceDistance(distance,targetPoints,why)) return false;
      double tp=NormalizePrice(isBuy ? entry+distance : entry-distance);
      double tolerance=MathMax(_Point,SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_SIZE))*1e-7;
      long minimum=0;
      if(!PriceLevelIsOnTradeGrid(entry,why) || !PriceLevelIsOnTradeGrid(tp,why) ||
         !BrokerMinimumDistancePoints(minimum,why,initialLimit)) return false;
      if((isBuy ? tp<=entry : tp>=entry) || MathAbs(MathAbs(tp-entry)-distance)>tolerance ||
         !BrokerDistanceAtLeast(MathAbs(tp-entry),minimum))
      { why="Standard FX TP violates price direction, distance or broker stops/freeze rules."; return false; }
      double grossEstimate=0.0;
      bool valued=OrderCalcProfit(isBuy ? ORDER_TYPE_BUY : ORDER_TYPE_SELL,_Symbol,vol,entry,tp,grossEstimate);
      if(!MathIsValidNumber(grossEstimate)) valued=false;
      effNetRR=(valued && MathIsValidNumber(grossEstimate) && riskRoundedAUD>0.0) ? grossEstimate/riskRoundedAUD : 0.0;
      Print(EA_COMMENT,": Standard FX TP price=",DoubleToString(tp,_Digits),
            " full-move account-currency estimate=",valued ? DoubleToString(grossEstimate,2) : "unavailable",
            "; informational, no cash-equality veto or TP adjustment.");
      tpOut=tp; tpPointsOut=(int)targetPoints; why=""; return true;
   }

   double commissionRT = CommissionPerLotPerSide * 2.0 * vol;

   // riskRoundedAUD is nominal loss for the final volume, not the buffered stress loss.
   double nominalAllInRisk = riskRoundedAUD;
   if(!IncludeCommissionInRisk) nominalAllInRisk += commissionRT;
   long rBaseCents=0;
   if(!AutoTPAUDCents(nominalAllInRisk,rBaseCents,why)) return false;
   if(rBaseCents<=0) { why="Nominal AUD-cent risk is invalid for AutoTP."; return false; }
   double rBase=(double)rBaseCents/100.0;
   long rrNumerator=0,rrDenominator=1;
   if(!AutoTPDecimalParts(NetRR_Target,rrNumerator,rrDenominator,why)) return false;
   const long maxMoneyInteger=9223372036854775807;
   if(rrNumerator<=0 || rBaseCents>(maxMoneyInteger-rrDenominator/2)/rrNumerator)
   { why="Net R cash multiplication exceeds the supported exact integer range."; return false; }
   long requiredNetCents=(rBaseCents*rrNumerator+rrDenominator/2)/rrDenominator;
   double requiredNetProfit = (double)requiredNetCents / 100.0;
   double requiredGrossProfit = requiredNetProfit + commissionRT;
   if(AutoTP_SafetyPoints != 0)
   { why="Automatic TP padding is not supported for nominal Net R."; return false; }
   ENUM_ORDER_TYPE ot = isBuy ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   // A full stop-sized favourable move avoids magnifying cent rounding on one point.
   bool portableValuation = (market || (initialLimit && CommissionPerLotPerSide>0.0)) &&
                            UsePriceDistanceInputs && IsPortableFXDistanceSymbol();
   double sampleDistance = portableValuation ? SL_PriceDistance : _Point;
   double testPrice = NormalizePrice(isBuy ? entry+sampleDistance : entry-sampleDistance);
   double sampleProfit = 0.0;
   if(testPrice<=0.0 || !OrderCalcProfit(ot,_Symbol,vol,entry,testPrice,sampleProfit) ||
      !MathIsValidNumber(sampleProfit) || sampleProfit<=0.0)
   { why="Cannot value the favourable TP reference move at "+DoubleToString(testPrice,_Digits); return false; }
   double rawDistance = requiredGrossProfit / sampleProfit * MathAbs(testPrice-entry);
   double tradeTick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   // Preserve fractional point/trade-tick ratios before normalizing final symbol digits.
   double scale = 100000000.0;
   if(!MathIsValidNumber(tradeTick) || tradeTick <= 0.0 || _Point <= 0.0 ||
      NormalizeDouble(tradeTick, 8) != tradeTick || NormalizeDouble(_Point, 8) != _Point ||
      tradeTick*scale > 2147483647.0 || _Point*scale > 2147483647.0)
   { why="Broker price grid precision/range is unsupported for exact AutoTP."; return false; }
   // Each factor fits signed32 bits, so their LCM product fits signed64 bits.
   long pointUnits=(long)MathRound(_Point*scale), tickUnits=(long)MathRound(tradeTick*scale);
   if(pointUnits <= 0 || tickUnits <= 0)
   { why="Broker price grid unavailable for AutoTP."; return false; }
   long a=pointUnits,b=tickUnits;
   while(b!=0) { long remainder=a%b; a=b; b=remainder; }
   double grid=(double)(pointUnits/a*tickUnits)/scale;
   double rawTP=isBuy ? entry+rawDistance : entry-rawDistance;
   double tp=NormalizePrice(MathRound(rawTP/grid)*grid);
   double points=0.0;
   long stopsLevel=0;
   if(!PriceLevelIsOnTradeGrid(tp, why) || !BrokerMinimumDistancePoints(stopsLevel, why, initialLimit)) return false;
   if((isBuy ? tp<=entry : tp>=entry) || !BrokerDistanceAtLeast(MathAbs(tp-entry), stopsLevel) ||
      !DistanceUnitsAreWhole(MathAbs(tp-entry), _Point, points) || points>2147483647.0)
   { why="Requested nominal Net R target violates broker price/stop constraints."; return false; }
   int pts=(int)points;
   double grossAtTP=0.0;
   if(!OrderCalcProfit(ot, _Symbol, vol, entry, tp, grossAtTP))
   { why="OrderCalcProfit failed while validating final TP."; return false; }
   double netAtTP=grossAtTP-commissionRT;
   long netAtTPCents=0;
   if(!AutoTPAUDCents(netAtTP,netAtTPCents,why)) return false;
   if(!portableValuation && netAtTPCents!=requiredNetCents)
   { why="Final normalized TP cannot satisfy the nominal Net R cash target on broker grids."; return false; }
   if(netAtTPCents<=0)
   { why="TP net estimate after commission is "+DoubleToString(netAtTP,2)+" AUD."; return false; }
   effNetRR=netAtTP/rBase;
   if(portableValuation)
      Print(EA_COMMENT,": TP ",DoubleToString(tp,_Digits)," estimated net AUD ",DoubleToString(netAtTP,2),
            ", requested AUD ",DoubleToString(requiredNetProfit,2),", commission AUD ",DoubleToString(commissionRT,2));

   tpOut = tp;
   tpPointsOut = pts;
   why = "";
   return true;
}

bool IsLimitPriceValid(double entry, bool isBuyLimit, string &why, bool initialLimit=false)
{
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   if(ask <= 0 || bid <= 0){ why="Bid/Ask not available."; return false; }

   long minDistancePoints=0;
   if(!BrokerMinimumDistancePoints(minDistancePoints, why, initialLimit) || !PriceLevelIsOnTradeGrid(entry, why)) return false;

   if(isBuyLimit)
   {
      if(!(entry < ask)){ why="Buy Limit entry is not below current Ask."; return false; }
      if(minDistancePoints > 0 && !BrokerDistanceAtLeast(ask-entry, minDistancePoints))
      {
         why = "Buy Limit entry is too close to current Ask: "+DoubleToString((ask-entry)/_Point,2)+" points; minimum "+IntegerToString(minDistancePoints)+".";
         return false;
      }
   }
   else
   {
      if(!(entry > bid)){ why="Sell Limit entry is not above current Bid."; return false; }
      if(minDistancePoints > 0 && !BrokerDistanceAtLeast(entry-bid, minDistancePoints))
      {
         why = "Sell Limit entry is too close to current Bid: "+DoubleToString((entry-bid)/_Point,2)+" points; minimum "+IntegerToString(minDistancePoints)+".";
         return false;
      }
   }

   why = "";
   return true;
}

bool CalcBufferedRiskForVolume(const double stopPoints, const int bufferPoints,
                               const double volume, const double commissionRTPerLot,
                               double &outRisk)
{
   double lossPerLot = 0.0;
   if(!CalcRiskFor1Lot(stopPoints + MathMax(0, bufferPoints), lossPerLot)) return false;
   outRisk = lossPerLot * volume;
   if(IncludeCommissionInRisk) outRisk += commissionRTPerLot * volume;
   return true;
}

bool ComputeVolumeFromRisk(double entry, double sl, double &outVol, double &outRiskRoundedAUD,
                           double &outRiskBufferedAUD, int &outBufferPoints, string &why, double heldVolume=0)
{
   // Legacy presets may say min 9 / target 10: target is still the nominal floor.
   double riskMin = MathMax(RiskAUD_Min, RiskAUD_Target);
   double riskMax = RiskAUD_Max;
   double riskTarget = riskMin;
   why = "";
   outRiskBufferedAUD = 0.0;
   outBufferPoints = MathMax(0, RiskSlippageBufferPoints);
   if(!MathIsValidNumber(riskMin) || !MathIsValidNumber(riskMax) ||
      !MathIsValidNumber(RiskAUD_Target) || RiskAUD_Target <= 0.0 || riskMin <= 0.0 || riskMax < riskMin)
   { why="RiskAUD_Min and RiskAUD_Max must define a positive risk band."; return false; }

   double stopPoints = MathAbs(entry - sl) / _Point;
   if(stopPoints <= 0){ why="Stop distance is zero/invalid."; return false; }

   double lossPerLotSL = 0.0;
   if(!CalcRiskFor1Lot(stopPoints, lossPerLotSL))
   { why="Failed to compute tick value based risk for 1 lot."; return false; }

   double commissionRTPerLot = 2.0 * CommissionPerLotPerSide;

   double riskPerLotSizing = lossPerLotSL;
   if(IncludeCommissionInRisk) riskPerLotSizing += commissionRTPerLot;
   if(riskPerLotSizing <= 0){ why="Total risk per lot invalid."; return false; }

   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if(!MathIsValidNumber(step) || !MathIsValidNumber(vmin) || !MathIsValidNumber(vmax) ||
      step <= 0.0 || vmin <= 0.0 || vmax < vmin)
   { why="Invalid broker volume grid."; return false; }
   // Whole step counts also support grids such as 0.25, unlike -log10(step).
   int digits = 8;
   double first = MathFloor(vmin / step);
   if(NormalizeDouble(first * step, digits) < vmin) first += 1.0;
   double last = MathCeil(vmax / step);
   if(NormalizeDouble(last * step, digits) > vmax) last -= 1.0;
   double count = MathMax(first, MathCeil(riskTarget / (riskPerLotSizing * step)));
   if(heldVolume > 0) count = MathRound(heldVolume/step);
   double vol = NormalizeDouble(count * step, digits);
   double riskSL = lossPerLotSL * vol;
   double riskCommission = commissionRTPerLot * vol;
   double riskTotal = IncludeCommissionInRisk ? (riskSL + riskCommission) : riskSL;
   // Check unrounded modeled loss; division rounding must never admit a below-target lot.
   if(heldVolume == 0 && riskTotal < riskMin)
   {
      count += 1.0;
      vol = NormalizeDouble(count * step, digits);
      riskSL = lossPerLotSL * vol;
      riskCommission = commissionRTPerLot * vol;
      riskTotal = IncludeCommissionInRisk ? (riskSL + riskCommission) : riskSL;
   }
   double previousVol = NormalizeDouble((count - 1.0) * step, digits);
   double previousRisk = IncludeCommissionInRisk
      ? (lossPerLotSL * previousVol + commissionRTPerLot * previousVol)
      : (lossPerLotSL * previousVol);
   if(heldVolume == 0 && count > first && previousVol >= vmin && previousRisk >= riskMin)
   {
      count -= 1.0;
      vol = previousVol;
      riskSL = lossPerLotSL * vol;
      riskCommission = commissionRTPerLot * vol;
      riskTotal = IncludeCommissionInRisk ? (riskSL + riskCommission) : riskSL;
      previousVol = NormalizeDouble((count - 1.0) * step, digits);
      previousRisk = IncludeCommissionInRisk
         ? (lossPerLotSL * previousVol + commissionRTPerLot * previousVol)
         : (lossPerLotSL * previousVol);
   }
   if(count < first || count > last || vol < vmin || vol > vmax ||
      MathAbs(vol - count * step) > 1e-10 || riskTotal < riskMin || riskTotal > riskMax ||
      (heldVolume > 0 && vol != heldVolume) ||
      (heldVolume == 0 && count > first && previousVol >= vmin && previousRisk >= riskMin))
   { why=StringFormat("No fitting lot: %.8f lots, nominal %.4f AUD, band %.4f to %.4f AUD, volume %.8f to %.8f.",vol,riskTotal,riskMin,riskMax,vmin,vmax); return false; }

   outVol = vol;
   outRiskRoundedAUD = riskTotal;
   outRiskBufferedAUD = riskTotal;

   if(riskTotal < riskMin){ why="Rounded risk is below RiskAUD_Min filter."; return false; }
   if(riskTotal > riskMax){ why="Rounded risk exceeds RiskAUD_Max filter."; return false; }

   // Portable auto-fit keeps the selected nominal lot and fits its cushion.
   // SlippagePoints remains request deviation, never a portable cushion floor.
   // Fixed buffers and nonportable automatic presets retain their legacy path.
   bool portableAutoFit = UsePriceDistanceInputs && AutoFitRiskSlippageBuffer;
   int configuredPreferredBuffer = MathMax(0, RiskSlippageBufferPoints);
   int minimumBuffer = portableAutoFit ? 0 : (AutoFitRiskSlippageBuffer
      ? (int)MathMin(configuredPreferredBuffer, MathMax(0, SlippagePoints))
      : configuredPreferredBuffer);
   int maximumBuffer = configuredPreferredBuffer;
   if(AutoFitRiskSlippageBuffer && configuredPreferredBuffer > 0)
   {
      double riskBandRatio = (riskMax / riskMin) - 1.0;
      if(!MathIsValidNumber(riskBandRatio) || riskBandRatio < 0.0)
      { why="Risk band cannot derive a conservative stop-distance buffer cap."; return false; }
      double conservativeDistanceCapRaw = stopPoints * (riskMax-riskMin) / riskMin;
      if(!MathIsValidNumber(conservativeDistanceCapRaw) || conservativeDistanceCapRaw < 0.0)
      { why="Risk band cannot derive a finite conservative stop-distance buffer cap."; return false; }
      maximumBuffer = configuredPreferredBuffer;
      if(conservativeDistanceCapRaw < (double)configuredPreferredBuffer)
         maximumBuffer = (int)MathFloor(conservativeDistanceCapRaw + 1e-9);
      if(maximumBuffer < minimumBuffer)
      {
         why = "Conservative stop-distance buffer cap is below the minimum derived from the configured preference and SlippagePoints.";
         return false;
      }
   }
   int chosenBuffer = maximumBuffer;
   if(maximumBuffer > 0)
   {
      double riskWorst = 0.0;
      if(!CalcBufferedRiskForVolume(stopPoints, maximumBuffer, vol, commissionRTPerLot, riskWorst))
      { why="Failed to compute worst-case risk for 1 lot."; return false; }

      while(!portableAutoFit && riskWorst > riskMax && vol - step >= vmin && heldVolume == 0)
      {
         double vNext = NormalizeDouble(vol - step, digits);
         double riskNext = IncludeCommissionInRisk
            ? (lossPerLotSL * vNext + commissionRTPerLot * vNext)
            : (lossPerLotSL * vNext);
         if(riskNext < riskMin) break;

         vol = vNext;
         riskSL = lossPerLotSL * vol;
         riskCommission = commissionRTPerLot * vol;
         riskTotal = IncludeCommissionInRisk ? (riskSL + riskCommission) : riskSL;

         if(!CalcBufferedRiskForVolume(stopPoints, maximumBuffer, vol, commissionRTPerLot, riskWorst))
         { why="Failed to compute worst-case risk for 1 lot."; return false; }
      }

      if(AutoFitRiskSlippageBuffer && riskWorst > riskMax)
      {
         double minimumRisk = 0.0;
         if(!CalcBufferedRiskForVolume(stopPoints, minimumBuffer, vol, commissionRTPerLot, minimumRisk))
         { why="Failed to compute automatic buffered risk for 1 lot."; return false; }
         if(minimumRisk > riskMax)
         {
            why = portableAutoFit ? "Nominal risk leaves no affordable automatic cushion." : "No automatic risk buffer at or above SlippagePoints fits RiskAUD_Max.";
            return false;
         }
         int low = minimumBuffer;
         int high = maximumBuffer;
         chosenBuffer = minimumBuffer;
         // Bounded monotonic search across whole MT5 points; no point-by-point retry.
         while(low <= high)
         {
            int mid = low + (high - low) / 2;
            double candidateRisk = 0.0;
            if(!CalcBufferedRiskForVolume(stopPoints, mid, vol, commissionRTPerLot, candidateRisk))
            { why="Failed to compute automatic buffered risk for 1 lot."; return false; }
            if(candidateRisk <= riskMax)
            {
               chosenBuffer = mid;
               low = mid + 1;
            }
            else high = mid - 1;
         }
         if(!CalcBufferedRiskForVolume(stopPoints, chosenBuffer, vol, commissionRTPerLot, riskWorst))
         { why="Failed to compute automatic buffered risk for 1 lot."; return false; }
      }

      outVol = vol;
      outRiskRoundedAUD = riskTotal;
      outRiskBufferedAUD = riskWorst;
      if(riskWorst > riskMax)
      {
         why = "Worst-case buffered risk exceeds RiskAUD_Max.";
         return false;
      }
   }

   if(riskTotal < riskMin || riskTotal > riskMax || vol < vmin || vol > vmax)
   { why="Final volume violates the nominal target floor or risk cap."; return false; }
   outBufferPoints = chosenBuffer;

   return true;
}

bool InPosition()
{
   if(!EnforceOneTradeAtATime) return false;
   return PositionSelect(_Symbol);
}

string ShortStableFingerprint(const string value)
{
   long h1 = 5381;
   long h2 = 52711;
   int len = StringLen(value);
   for(int i = 0; i < len; i++)
   {
      long ch = (long)StringGetCharacter(value, i);
      h1 = (h1 * 33 + ch) % 2147483647;
      h2 = (h2 * 131 + ch) % 2147483629;
   }
   return StringFormat("%08X%08X", (uint)h1, (uint)h2);
}

string StandardMarketTokenFingerprint()
{
   return ShortStableFingerprint(StandardMarketExecutionToken);
}

string StandardMarketGlobalKey()
{
   long login = (long)AccountInfoInteger(ACCOUNT_LOGIN);
   string identity = (string)login + "|" + _Symbol + "|" +
                     IntegerToString(MagicNumber) + "|" + StandardMarketExecutionToken;
   string fingerprint = ShortStableFingerprint(identity);
   string key = "TraderMkt." + (string)login + "." +
                IntegerToString(MagicNumber) + "." + fingerprint;
   if(StringLen(key) > 63)
      key = "TraderMkt." + fingerprint;
   return key;
}

bool ValidateTradingReadiness(const bool isBuy, string &why)
{
   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED))
   { why = "Terminal AutoTrading is disabled."; return false; }
   if(!MQLInfoInteger(MQL_TRADE_ALLOWED))
   { why = "EA trading is disabled; enable Allow Algo Trading for this Expert."; return false; }
   if(!AccountInfoInteger(ACCOUNT_TRADE_ALLOWED))
   { why = "Trading is not allowed for this account."; return false; }
   if(!AccountInfoInteger(ACCOUNT_TRADE_EXPERT))
   { why = "Expert trading is not allowed for this account."; return false; }

   long tradeMode = SymbolInfoInteger(_Symbol, SYMBOL_TRADE_MODE);
   if(tradeMode == SYMBOL_TRADE_MODE_DISABLED)
   { why = "Trading is disabled for this symbol."; return false; }
   if(tradeMode == SYMBOL_TRADE_MODE_CLOSEONLY)
   { why = "Symbol is close-only; a new order is not allowed."; return false; }
   if(isBuy && tradeMode == SYMBOL_TRADE_MODE_SHORTONLY)
   { why = "Symbol is short-only; Buy is not allowed."; return false; }
   if(!isBuy && tradeMode == SYMBOL_TRADE_MODE_LONGONLY)
   { why = "Symbol is long-only; Sell is not allowed."; return false; }

   if(!SymbolSelect(_Symbol, true))
   { why = "Chart symbol could not be selected in Market Watch."; return false; }
   why = "";
   return true;
}

bool ValidateVolumeForBroker(const double volume, string &why)
{
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(vmin <= 0.0 || vmax <= 0.0 || step <= 0.0)
   { why = "Broker volume minimum/maximum/step is unavailable."; return false; }
   if(volume < vmin - 1e-9)
   { why = "Calculated volume is below the broker minimum."; return false; }
   if(volume > vmax + 1e-9)
   { why = "Calculated volume exceeds the broker maximum."; return false; }
   double stepCount = volume / step;
   if(MathAbs(stepCount - MathRound(stepCount)) > 1e-7)
   { why = "Calculated volume is not aligned to the broker volume step."; return false; }
   why = "";
   return true;
}

bool ValidateMarketStopsAtLiveQuote(const bool isBuy,
                                    const double bid,
                                    const double ask,
                                    const double sl,
                                    const double tp,
                                    string &why)
{
   long requiredPoints=0;
   if(!BrokerMinimumDistancePoints(requiredPoints, why) || bid<=0.0 || ask<bid ||
      !PriceLevelIsOnTradeGrid(sl, why) || !PriceLevelIsOnTradeGrid(tp, why)) return false;
   double closeSideAnchor = isBuy ? bid : ask;

   if(isBuy)
   {
      if(!(sl < closeSideAnchor && tp > closeSideAnchor))
      { why = StringFormat("Buy SL/TP are on an invalid side of the live Bid. Quote %.*f, SL %.*f, TP %.*f, minimum %d points.",_Digits,closeSideAnchor,_Digits,sl,_Digits,tp,(int)requiredPoints); return false; }
      if(requiredPoints > 0 && (!BrokerDistanceAtLeast(closeSideAnchor-sl, requiredPoints) || !BrokerDistanceAtLeast(tp-closeSideAnchor, requiredPoints)))
      { why = StringFormat("Buy SL/TP violate the broker stop/freeze distance at the live Bid. Quote %.*f, SL %.*f, TP %.*f, minimum %d points.",_Digits,closeSideAnchor,_Digits,sl,_Digits,tp,(int)requiredPoints); return false; }
   }
   else
   {
      if(!(sl > closeSideAnchor && tp < closeSideAnchor))
      { why = StringFormat("Sell SL/TP are on an invalid side of the live Ask. Quote %.*f, SL %.*f, TP %.*f, minimum %d points.",_Digits,closeSideAnchor,_Digits,sl,_Digits,tp,(int)requiredPoints); return false; }
      if(requiredPoints > 0 && (!BrokerDistanceAtLeast(sl-closeSideAnchor, requiredPoints) || !BrokerDistanceAtLeast(closeSideAnchor-tp, requiredPoints)))
      { why = StringFormat("Sell SL/TP violate the broker stop/freeze distance at the live Ask. Quote %.*f, SL %.*f, TP %.*f, minimum %d points.",_Digits,closeSideAnchor,_Digits,sl,_Digits,tp,(int)requiredPoints); return false; }
   }
   why = "";
   return true;
}

void LogStandardMarketOutcome(const string outcome,
                              const bool isBuy,
                              const double entry,
                              const double sl,
                              const double tp,
                              const double volume,
                              const double risk,
                              const string tokenFingerprint,
                              const uint retcode,
                              const string retcodeDescription,
                              const ulong orderTicket,
                              const ulong dealTicket,
                              const string reason)
{
   int digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   Print(EA_COMMENT,
         ": mode=standard_market outcome=", outcome,
         " symbol=", _Symbol,
         " side=", (isBuy ? "buy" : "sell"),
         " entry=", DoubleToString(entry, digits),
         " sl=", DoubleToString(sl, digits),
         " tp=", DoubleToString(tp, digits),
         " volume=", DoubleToString(volume, 8),
         " risk=", DoubleToString(risk, 2),
         " token_fp=", tokenFingerprint,
         " retcode=", (string)retcode,
         " retcode_description=", retcodeDescription,
         " order=", (string)orderTicket,
         " deal=", (string)dealTicket,
         " reason=", reason);
}

bool AcquireStandardMarketGateLock(int &lockHandle, string &why)
{
   lockHandle = INVALID_HANDLE;
   string lockName = "TraderMarketExecutionGate.lck";
   for(int attempt = 0; attempt < 20; attempt++)
   {
      ResetLastError();
      lockHandle = FileOpen(lockName, FILE_READ | FILE_WRITE | FILE_BIN | FILE_COMMON);
      if(lockHandle != INVALID_HANDLE)
      {
         why = "";
         return true;
      }
      Sleep(25);
   }
   why = "Could not acquire the exclusive terminal-common execution gate lock. error=" + IntegerToString(GetLastError());
   return false;
}

bool HasBlockingPendingOrderForMarket(ulong &ticketOut)
{
   ticketOut = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0 || !OrderSelect(ticket)) continue;
      if(OrderGetString(ORDER_SYMBOL) != _Symbol) continue;
      if((int)OrderGetInteger(ORDER_MAGIC) != MagicNumber) continue;
      ticketOut = ticket;
      return true;
   }
   return false;
}

bool ConsumeStandardMarketToken(string &why, bool &alreadyConsumed)
{
   alreadyConsumed = false;
   string key = StandardMarketGlobalKey();
   if(StringLen(key) > 63)
   { why = "Internal token-gate key exceeds the MT5 63-character limit."; return false; }

   int lockHandle = INVALID_HANDLE;
   if(!AcquireStandardMarketGateLock(lockHandle, why)) return false;

   if(GlobalVariableCheck(key))
   {
      double currentValue = GlobalVariableGet(key);
      if(currentValue != 0.0)
      {
         alreadyConsumed = true;
         why = "Execution token was already consumed; download a newly generated market .set for an explicit retry.";
         FileClose(lockHandle);
         return false;
      }
   }

   double marker = (double)TimeLocal();
   if(marker <= 0.0) marker = 1.0;
   ResetLastError();
   bool marked = GlobalVariableCheck(key)
      ? GlobalVariableSetOnCondition(key, marker, 0.0)
      : (GlobalVariableSet(key, marker) != 0);
   if(!marked)
   {
      if(GlobalVariableCheck(key) && GlobalVariableGet(key) != 0.0)
      {
         alreadyConsumed = true;
         why = "Execution token was already consumed; download a newly generated market .set for an explicit retry.";
      }
      else
      {
         why = "Could not atomically consume the terminal-global execution token. error=" + IntegerToString(GetLastError());
      }
      FileClose(lockHandle);
      return false;
   }
   GlobalVariablesFlush();
   FileClose(lockHandle);
   why = "";
   return true;
}

bool ExecuteStandardMarketOnce()
{
   if(g_marketExecutionHandled) return false;
   g_marketExecutionHandled = true;

   bool isBuy = (StandardMarketSide == STD_MARKET_BUY);
   string tokenFingerprint = StandardMarketTokenFingerprint();
   string why = "";
   if(!OrdersEnabled)
   {
      LogStandardMarketOutcome("orders_disabled", isBuy, 0, 0, 0, 0, 0, tokenFingerprint, 0, "not_sent", 0, 0,
                               "OrdersEnabled is false; no token was consumed and no order was sent.");
      return false;
   }
   if(StringLen(StandardMarketExecutionToken) < 16)
   {
      LogStandardMarketOutcome("invalid_token", isBuy, 0, 0, 0, 0, 0, tokenFingerprint, 0, "not_sent", 0, 0,
                               "StandardMarketExecutionToken is missing/too short; download a new market .set.");
      return false;
   }
   if(EnforceOneTradeAtATime && PositionSelect(_Symbol))
   {
      LogStandardMarketOutcome("blocked_one_trade_rule", isBuy, 0, 0, 0, 0, 0, tokenFingerprint, 0, "not_sent", 0, 0,
                               "An open position already exists for this symbol; no token was consumed.");
      return false;
   }
   ulong blockingPendingTicket = 0;
   if(EnforceOneTradeAtATime && HasBlockingPendingOrderForMarket(blockingPendingTicket))
   {
      LogStandardMarketOutcome("blocked_one_trade_rule", isBuy, 0, 0, 0, 0, 0, tokenFingerprint, 0, "not_sent", blockingPendingTicket, 0,
                               "This EA already has a pending order for the symbol/magic; no token was consumed.");
      return false;
   }
   if(!ValidateTradingReadiness(isBuy, why))
   {
      LogStandardMarketOutcome("blocked_trade_readiness", isBuy, 0, 0, 0, 0, 0, tokenFingerprint, 0, "not_sent", 0, 0, why);
      return false;
   }

   MqlTick liveTick;
   if(!SymbolInfoTick(_Symbol, liveTick) || liveTick.bid <= 0.0 || liveTick.ask <= 0.0)
   {
      LogStandardMarketOutcome("blocked_live_quote", isBuy, 0, 0, 0, 0, 0, tokenFingerprint, 0, "not_sent", 0, 0,
                               "Live Bid/Ask is unavailable; no token was consumed.");
      return false;
   }

   double entry = NormalizePrice(isBuy ? liveTick.ask : liveTick.bid);
   double sl = 0.0;
   double tp = 0.0;
   double volume = 0.0;
   double riskRounded = 0.0;
   double riskBuffered = 0.0;
   int chosenRiskBuffer = 0;
   if(!BuildSLFromDistance(entry, isBuy, sl, why))
   {
      LogStandardMarketOutcome("invalid_stops", isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint, 0, "not_sent", 0, 0, why);
      return false;
   }
   if(!ComputeVolumeFromRisk(entry, sl, volume, riskRounded, riskBuffered, chosenRiskBuffer, why))
   {
      LogStandardMarketOutcome("invalid_risk", isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint, 0, "not_sent", 0, 0, why);
      return false;
   }
   if(!ValidateVolumeForBroker(volume, why))
   {
      LogStandardMarketOutcome("invalid_volume", isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint, 0, "not_sent", 0, 0, why);
      return false;
   }

   int autoTpPts = 0;
   double effectiveNetRR = 0.0;
   if(AutoTP_NetRR_Enabled)
   {
      if(!ComputeAutoTP_NetRR(entry, isBuy, volume, riskRounded, riskBuffered, tp, autoTpPts, effectiveNetRR, why, true))
      {
         LogStandardMarketOutcome("invalid_stops", isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint, 0, "not_sent", 0, 0, why);
         return false;
      }
   }
   else if(!BuildTPManualFromDistance(entry, isBuy, tp, why))
   {
      LogStandardMarketOutcome("invalid_stops", isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint, 0, "not_sent", 0, 0, why);
      return false;
   }
   if(!ValidateMarketStopsAtLiveQuote(isBuy, liveTick.bid, liveTick.ask, sl, tp, why))
   {
      LogStandardMarketOutcome("invalid_stops", isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint, 0, "not_sent", 0, 0, why);
      return false;
   }

   Print(EA_COMMENT,
         ": mode=standard_market preflight symbol=", _Symbol,
         " side=", (isBuy ? "buy" : "sell"),
         " live_bid=", DoubleToString(liveTick.bid, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " live_ask=", DoubleToString(liveTick.ask, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " entry=", DoubleToString(entry, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " sl=", DoubleToString(sl, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " tp=", DoubleToString(tp, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " volume=", DoubleToString(volume, 8),
         " risk=", DoubleToString(riskRounded, 2),
         " risk_buffer_points=", IntegerToString(chosenRiskBuffer),
         " token_fp=", tokenFingerprint);

   bool alreadyConsumed = false;
   if(!ConsumeStandardMarketToken(why, alreadyConsumed))
   {
      LogStandardMarketOutcome(alreadyConsumed ? "already_consumed_token" : "token_gate_error",
                               isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint,
                               0, "not_sent", 0, 0, why);
      return false;
   }

   bool sendOk = isBuy
      ? trade.Buy(volume, _Symbol, 0.0, sl, tp, EA_COMMENT + " standard market")
      : trade.Sell(volume, _Symbol, 0.0, sl, tp, EA_COMMENT + " standard market");
   uint retcode = trade.ResultRetcode();
   string retcodeDescription = trade.ResultRetcodeDescription();
   ulong orderTicket = (ulong)trade.ResultOrder();
   ulong dealTicket = (ulong)trade.ResultDeal();
   bool accepted = sendOk && IsTradePlacementAccepted(retcode) && (orderTicket > 0 || dealTicket > 0);
   if(accepted)
   {
      LogStandardMarketOutcome("accepted", isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint,
                               retcode, retcodeDescription, orderTicket, dealTicket, "Broker accepted the one-shot market request.");
      return true;
   }

   LogStandardMarketOutcome("rejected", isBuy, entry, sl, tp, volume, riskRounded, tokenFingerprint,
                            retcode, retcodeDescription, orderTicket, dealTicket,
                            "The token remains consumed for safety; download a newly generated market .set for an explicit retry.");
   return false;
}

void CancelAllPendingByMagic()
{
   int total = OrdersTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0) continue;
      if(!OrderSelect(ticket)) continue;

      if(OrderGetString(ORDER_SYMBOL) != _Symbol) continue;
      if((int)OrderGetInteger(ORDER_MAGIC) != MagicNumber) continue;

      long type = OrderGetInteger(ORDER_TYPE);
      if(type == ORDER_TYPE_BUY_LIMIT || type == ORDER_TYPE_SELL_LIMIT)
      {
         if(!trade.OrderDelete(ticket))
         {
            Print(EA_COMMENT, ": Failed to delete pending order #", ticket,
                  ". retcode=", trade.ResultRetcode(),
                  " (", trade.ResultRetcodeDescription(), ")");
         }
      }
   }

   g_ticket = 0;
   g_armStartTime = 0;
   g_expireAt = 0;
}

int PendingMinutes(const bool trendline)
{
   if(PendingCancelAfterMinutes == -1) return trendline ? 0 : 60;
   return PendingCancelAfterMinutes;
}

datetime ComputeExpireAt(const bool trendline=false)
{
   if(PendingMinutes(trendline) <= 0) return 0;
   datetime now = TimeCurrent();
   datetime exp = now + (datetime)(PendingMinutes(trendline) * 60);
   if(exp <= now) exp = now + 60;
   return exp;
}

bool PendingAgeExpired()
{
   if(PendingMinutes(false) <= 0) return false;
   if(g_armStartTime <= 0) return false;
   long ageSec = (long)(TimeCurrent() - g_armStartTime);
   return (ageSec >= (long)PendingMinutes(false) * 60L);
}

// ---------- EMA bounce helpers ----------
bool GetBufferValue(const int handle, const int bufferIndex, const int shift, double &outVal)
{
   double buf[];
   ArraySetAsSeries(buf, true);
   if(CopyBuffer(handle, bufferIndex, shift, 1, buf) != 1) return false;
   outVal = buf[0];
   return true;
}

double SelectEmaBounceReference(const double fastValue,
                                const double slowValue,
                                const double trendValue)
{
   if(!UseDualEMA) return trendValue;
   return (BounceReferenceEMA == EMA_BOUNCE_FAST ? fastValue : slowValue);
}

bool ValidateEmaBouncePeriods()
{
   if(UseDualEMA)
   {
      if(FastEMAPeriod <= 0 || SlowEMAPeriod <= 0)
      {
         Print(EA_COMMENT, ": EMA Bounce initialization failed: FastEMAPeriod and SlowEMAPeriod must both be positive in dual-EMA mode.");
         return false;
      }
      return true;
   }
   if(TrendEMAPeriod <= 0)
   {
      Print(EA_COMMENT, ": EMA Bounce initialization failed: TrendEMAPeriod must be positive in single-EMA mode.");
      return false;
   }
   return true;
}

bool GetEmaBounceSignal(ENUM_ORDER_TYPE &outType)
{
   double c1 = iClose(_Symbol, _Period, 1);
   double o1 = iOpen(_Symbol,  _Period, 1);
   if(c1 == 0 || o1 == 0) return false;

   bool candleBear = (c1 < o1);
   bool candleBull = (c1 > o1);

   bool up=false, down=false;

   if(UseDualEMA)
   {
      double fast1=0, slow1=0;
      if(!GetBufferValue(hFast, 0, 1, fast1)) return false;
      if(!GetBufferValue(hSlow, 0, 1, slow1)) return false;
      double reference1 = SelectEmaBounceReference(fast1, slow1, 0.0);

      up   = (c1 > reference1 && fast1 > slow1);
      down = (c1 < reference1 && fast1 < slow1);
   }
   else
   {
      double ema1=0;
      if(!GetBufferValue(hTrend, 0, 1, ema1)) return false;
      double reference1 = SelectEmaBounceReference(0.0, 0.0, ema1);
      up   = (c1 > reference1);
      down = (c1 < reference1);
   }

   if(up && candleBear){ outType = ORDER_TYPE_BUY;  return true; }
   if(down && candleBull){ outType = ORDER_TYPE_SELL; return true; }

   return false;
}

bool PlaceMarketEmaBounce()
{
   ENUM_ORDER_TYPE sigType;
   if(!GetEmaBounceSignal(sigType)) return false;

   bool isBuy = (sigType == ORDER_TYPE_BUY);

   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   if(ask <= 0 || bid <= 0) return false;

   double entry = NormalizePrice(isBuy ? ask : bid);

   string why="";
   double sl=0, tp=0;

   if(!BuildSLFromDistance(entry, isBuy, sl, why)) return false;

   double vol=0, riskRounded=0, riskBuffered=0;
   int chosenRiskBuffer=0;
   if(!ComputeVolumeFromRisk(entry, sl, vol, riskRounded, riskBuffered, chosenRiskBuffer, why)) return false;

   int autoTpPts=0;
   double effNetRR=0.0;

   if(AutoTP_NetRR_Enabled)
   {
      if(!ComputeAutoTP_NetRR(entry, isBuy, vol, riskRounded, riskBuffered, tp, autoTpPts, effNetRR, why)) return false;
   }
   else
   {
      if(!BuildTPManualFromDistance(entry, isBuy, tp, why)) return false;
   }

   bool ok=false;
   if(isBuy) ok = trade.Buy(vol, _Symbol, 0.0, sl, tp, EA_COMMENT);
   else      ok = trade.Sell(vol, _Symbol, 0.0, sl, tp, EA_COMMENT);

   return ok;
}

bool PlacePendingTrendlineGeneration(const long generation)
{
   if(UsePriceDistanceInputs && RequireNamedTrendline && !TrendlineExists(g_trendName))
   {
      g_lastPendingBrokerAttempted = false;
      g_lastPendingAcceptanceMismatch = false;
      Print(EA_COMMENT, ": Named trendline became unavailable before placement: ", g_trendName);
      return false;
   }
   bool isBuyLimit = (Direction == TL_BUY_LIMIT);
   datetime barTime = iTime(_Symbol, _Period, 0);
   double entry = GetTrendlinePriceAtTime(g_trendName, barTime);
   if(entry <= 0.0)
   {
      Print(EA_COMMENT, ": Trendline entry is invalid/non-positive.");
      return false;
   }

   string why="";
   return PlaceOrReplacePendingLimitAtEntry(isBuyLimit, entry, false,
                                            TrendlineOrderComment(generation), why);
}

bool PlaceOrReplacePendingTrendline()
{
   return PlacePendingTrendlineGeneration(TrendlineArmGeneration);
}

bool IsTradePlacementAccepted(const uint retcode)
{
   return (retcode == TRADE_RETCODE_DONE ||
           retcode == TRADE_RETCODE_DONE_PARTIAL ||
           retcode == TRADE_RETCODE_PLACED);
}

bool IsPendingLimitTicketMatching(const ulong ticket,
                                   const bool isBuyLimit,
                                   const double entry,
                                   const string requiredComment)
{
   if(ticket == 0 || !OrderSelect(ticket)) return false;
   if(OrderGetString(ORDER_SYMBOL) != _Symbol) return false;
   if((int)OrderGetInteger(ORDER_MAGIC) != MagicNumber) return false;
   long requiredType = isBuyLimit ? ORDER_TYPE_BUY_LIMIT : ORDER_TYPE_SELL_LIMIT;
   if(OrderGetInteger(ORDER_TYPE) != requiredType) return false;
   if(OrderGetString(ORDER_COMMENT) != requiredComment) return false;
   double orderPrice = OrderGetDouble(ORDER_PRICE_OPEN);
   double tolerance = MathMax(_Point * 0.5, 1e-10);
   return (MathAbs(orderPrice - entry) <= tolerance);
}

bool FindMatchingPendingLimit(const bool isBuyLimit,
                               const double entry,
                               const string requiredComment,
                               ulong &ticketOut)
{
   ticketOut = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      ulong ticket = OrderGetTicket(i);
      if(IsPendingLimitTicketMatching(ticket, isBuyLimit, entry, requiredComment))
      {
         ticketOut = ticket;
         return true;
      }
   }
   return false;
}

bool FindAnyPendingLimitForEA(ulong &ticketOut)
{
   ticketOut = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0 || !OrderSelect(ticket)) continue;
      if(OrderGetString(ORDER_SYMBOL) != _Symbol) continue;
      if((int)OrderGetInteger(ORDER_MAGIC) != MagicNumber) continue;
      long type = OrderGetInteger(ORDER_TYPE);
      if(type == ORDER_TYPE_BUY_LIMIT || type == ORDER_TYPE_SELL_LIMIT)
      {
         ticketOut = ticket;
         return true;
      }
   }
   return false;
}

struct TrendlineLifecycleRecord
{
   bool     exists;
   bool     legacyPreflight;
   long     generation;
   long     blockedGeneration;
   bool     working;
   bool     replacing;
   ulong    ticket;
   datetime expiration;
   long     orderType;
   string   orderComment;
};

// The fingerprint scopes both the terminal-global cache and the indefinite
// FILE_COMMON record to this exact account/server, symbol, magic, strategy and line.
string TrendlineLifecycleFingerprint()
{
   long login = (long)AccountInfoInteger(ACCOUNT_LOGIN);
   string identity = AccountInfoString(ACCOUNT_SERVER) + "|" + (string)login + "|" +
                     _Symbol + "|" + IntegerToString(MagicNumber) + "|trendline|" +
                     g_trendName;
   return ShortStableFingerprint(identity);
}

string TrendlineLifecycleGlobalKey(){ return "TraderTL." + TrendlineLifecycleFingerprint(); }
string TrendlineLifecycleStateFile(){ return "TraderTL." + TrendlineLifecycleFingerprint() + ".state"; }

string TrendlineOrderComment(const long generation)
{
   // 28 characters at the supported generation maximum: safe for common MT5 comment limits.
   return "TL" + TrendlineLifecycleFingerprint() + ":" + (string)generation;
}

bool AcquireTrendlineLifecycleLock(int &lockHandle, string &why)
{
   lockHandle = INVALID_HANDLE;
   const string lockName = "TraderTrendlineLifecycleGate.lck";
   for(int attempt = 0; attempt < 20; attempt++)
   {
      ResetLastError();
      lockHandle = FileOpen(lockName, FILE_READ | FILE_WRITE | FILE_BIN | FILE_COMMON);
      if(lockHandle != INVALID_HANDLE)
      {
         why = "";
         return true;
      }
      Sleep(25);
   }
   why = "Could not acquire the exclusive terminal-common trendline lifecycle gate lock. error=" + IntegerToString(GetLastError());
   return false;
}

bool TrendlineArmGenerationIsValid()
{
   return (TrendlineArmGeneration > 0 && TrendlineArmGeneration <= TRENDLINE_ARM_GENERATION_MAX);
}

void ClearTrendlineLifecycleRecord(TrendlineLifecycleRecord &record)
{
   record.exists = false;
   record.legacyPreflight = false;
   record.generation = 0;
   record.blockedGeneration = 0;
   record.working = false;
   record.replacing = false;
   record.ticket = 0;
   record.expiration = 0;
   record.orderType = -1;
   record.orderComment = "";
}

long TrendlineHighestHandled(const TrendlineLifecycleRecord &record)
{
   return MathMax(record.generation, record.blockedGeneration);
}

bool TrendlineStateIsWorking(const double state)
{
   return (MathAbs(state - ((double)MathFloor(state) + 0.5)) < 0.000001);
}

bool SameTrendlineLifecycleRecord(const TrendlineLifecycleRecord &left,
                                  const TrendlineLifecycleRecord &right)
{
   return (left.exists == right.exists && left.generation == right.generation &&
           left.blockedGeneration == right.blockedGeneration && left.working == right.working &&
           left.replacing == right.replacing && left.ticket == right.ticket &&
           left.expiration == right.expiration && left.orderType == right.orderType &&
           left.orderComment == right.orderComment);
}

bool IsUnsignedDecimalText(const string value)
{
   int length = StringLen(value);
   if(length <= 0 || length > 19) return false;
   if(length == 19 && StringCompare(value, "9223372036854775807") > 0) return false;
   for(int i = 0; i < length; i++)
   {
      ushort ch = StringGetCharacter(value, i);
      if(ch < 48 || ch > 57) return false;
   }
   return true;
}

bool ParseNonnegativeLongStrict(const string value, long &parsed)
{
   parsed = 0;
   if(!IsUnsignedDecimalText(value)) return false;
   parsed = StringToInteger(value);
   return parsed >= 0;
}

bool ParseLifecycleExpiration(const string text, long &seconds, bool &legacy)
{
   legacy = false;
   if(ParseNonnegativeLongStrict(text, seconds)) return seconds <= (long)D'3000.12.31 23:59:59';
   // 2.58 cast datetime to its full, calendar-formatted representation.
   if(StringLen(text) != 19) return false;
   datetime parsed = StringToTime(text);
   if(TimeToString(parsed, TIME_DATE | TIME_SECONDS) != text) return false;
   seconds = (long)parsed;
   legacy = true;
   return true;
}

bool ReadTrendlineLifecycleRecord(TrendlineLifecycleRecord &record, string &why)
{
   ClearTrendlineLifecycleRecord(record);
   string fileName = TrendlineLifecycleStateFile();
   if(!FileIsExist(fileName, FILE_COMMON)){ why = ""; return true; }
   int handle = FileOpen(fileName, FILE_READ | FILE_TXT | FILE_COMMON | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   { why = "Could not open durable trendline lifecycle state. error=" + IntegerToString(GetLastError()); return false; }
   int fileSize = (int)FileSize(handle);
   string line = (fileSize > 0 ? FileReadString(handle, fileSize) : "");
   bool atEnd = FileIsEnding(handle);
   FileClose(handle);
   if(!atEnd || StringFind(line, "\r") >= 0 || StringFind(line, "\n") >= 0)
   { why = "Durable trendline lifecycle state contains trailing or extra content."; return false; }
   string fields[];
   int fieldCount = StringSplit(line, '|', fields);
   if(fieldCount > 0 && fields[0] == "TraderTLV2")
   { why = "Legacy V2 trendline lifecycle state has no immutable order type; it is left disarmed."; return false; }
   if(fieldCount != 10 || fields[0] != "TraderTLV3" || fields[1] != TrendlineLifecycleFingerprint())
   { why = "Durable trendline lifecycle state is corrupt or belongs to another lifecycle."; return false; }
   if((fields[4] != "0" && fields[4] != "1") || (fields[5] != "0" && fields[5] != "1"))
   { why = "Durable trendline lifecycle Boolean fields must be exactly 0 or 1."; return false; }
   long generation=0, blocked=0, ticketValue=0, expirationValue=0, orderType=0;
   bool legacy = false;
   if(!ParseLifecycleExpiration(fields[7], expirationValue, legacy))
   { why = "Durable trendline expiration is malformed or out of range."; return false; }
   if(!ParseNonnegativeLongStrict(fields[2], generation) ||
      !ParseNonnegativeLongStrict(fields[3], blocked) ||
      !ParseNonnegativeLongStrict(fields[6], ticketValue) ||
      !ParseNonnegativeLongStrict(fields[8], orderType))
   { why = "Durable trendline lifecycle numeric fields are malformed or overflowed."; return false; }
   record.generation = generation;
   record.blockedGeneration = blocked;
   record.working = (fields[4] == "1");
   record.replacing = (fields[5] == "1");
   record.ticket = (ulong)ticketValue;
   record.expiration = (datetime)expirationValue;
   record.orderType = orderType;
   record.orderComment = fields[9];
   if(record.generation <= 0 || record.blockedGeneration < record.generation ||
      record.blockedGeneration > TRENDLINE_ARM_GENERATION_MAX ||
      record.orderComment != TrendlineOrderComment(record.generation) ||
      (record.orderType != ORDER_TYPE_BUY_LIMIT && record.orderType != ORDER_TYPE_SELL_LIMIT) ||
      (record.replacing && (!record.working || record.ticket == 0)))
   { why = "Durable trendline lifecycle state is contradictory; the line is left disarmed for safety."; return false; }
   // This 2.58 reservation could not pass its own write/readback before placement.
   record.legacyPreflight = legacy && record.working && !record.replacing &&
                            record.ticket == 0 && record.expiration == 0 &&
                            record.generation == record.blockedGeneration;
   record.exists = true;
   why = "";
   return true;
}

bool WriteTrendlineLifecycleRecord(const TrendlineLifecycleRecord &record, string &why)
{
   string fileName = TrendlineLifecycleStateFile();
   ResetLastError();
   int handle = FileOpen(fileName, FILE_WRITE | FILE_TXT | FILE_COMMON | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   { why = "Could not write durable trendline lifecycle state. error=" + IntegerToString(GetLastError()); return false; }
   string line = "TraderTLV3|" + TrendlineLifecycleFingerprint() + "|" +
                 (string)record.generation + "|" + (string)record.blockedGeneration + "|" +
                 (record.working ? "1" : "0") + "|" + (record.replacing ? "1" : "0") + "|" +
                 (string)record.ticket + "|" + IntegerToString((long)record.expiration) + "|" +
                 (string)record.orderType + "|" + record.orderComment;
   ResetLastError();
   uint written = FileWriteString(handle, line);
   int writeError = GetLastError();
   ResetLastError();
   FileFlush(handle);
   int flushError = GetLastError();
   FileClose(handle);
   if(written != (uint)StringLen(line) || writeError != 0 || flushError != 0)
   { why = "Durable trendline lifecycle write was short or failed."; return false; }
   TrendlineLifecycleRecord verified;
   if(!ReadTrendlineLifecycleRecord(verified, why) || !SameTrendlineLifecycleRecord(verified, record))
   { if(why == "") why = "Durable trendline lifecycle verification mismatch."; return false; }
   why = "";
   return true;
}

void LogTrendlineLifecycle(const string state, const string source, const string detail)
{
   if(g_trendlineLifecycleStatus == state) return;
   g_trendlineLifecycleStatus = state;
   Print(EA_COMMENT, ": mode=trendline state=", state,
         " source=", source,
         " line=", g_trendName,
         " generation=", (string)TrendlineArmGeneration,
         " ", detail);
}

bool PersistTrendlineLifecycleRecord(const TrendlineLifecycleRecord &expected,
                                     const TrendlineLifecycleRecord &replacement,
                                     string &why)
{
   int lockHandle = INVALID_HANDLE;
   if(!AcquireTrendlineLifecycleLock(lockHandle, why)) return false;
   TrendlineLifecycleRecord current;
   string readWhy = "";
   bool readable = ReadTrendlineLifecycleRecord(current, readWhy);
   bool stored = readable && SameTrendlineLifecycleRecord(current, expected) &&
                 WriteTrendlineLifecycleRecord(replacement, why);
   if(stored)
   {
      GlobalVariableSet(TrendlineLifecycleGlobalKey(),
                        replacement.working ? (double)replacement.generation + 0.5
                                            : (double)TrendlineHighestHandled(replacement));
      GlobalVariablesFlush();
   }
   FileClose(lockHandle);
   if(!stored)
   {
      if(!readable) why = readWhy;
      else if(why == "") why = "The durable trendline lifecycle changed concurrently; no order will be sent.";
      return false;
   }
   why = "";
   return true;
}

bool LoadTrendlineLifecycleRecord(TrendlineLifecycleRecord &record, string &why)
{
   if(!ReadTrendlineLifecycleRecord(record, why)) return false;
   if(record.exists) return true; // Durable state always takes precedence over the expiring cache.
   string key = TrendlineLifecycleGlobalKey();
   if(!GlobalVariableCheck(key)){ why = ""; return true; }
   double legacyState = GlobalVariableGet(key);
   if(legacyState < 0.0 || legacyState > (double)TRENDLINE_ARM_GENERATION_MAX + 0.5)
   { why = "Expired-cache migration found invalid trendline state; the line is left disarmed for safety."; return false; }
   ClearTrendlineLifecycleRecord(record);
   // V2/cache-only records lack immutable order type and are not safe to migrate.
   why = "Legacy trendline lifecycle state has no immutable order type; it is left disarmed for safety.";
   return false;
}

bool IsTrendlinePendingIdentity(const ulong ticket, const TrendlineLifecycleRecord &record)
{
   if(ticket == 0 || record.orderComment == "" || !OrderSelect(ticket)) return false;
   if(OrderGetString(ORDER_SYMBOL) != _Symbol || (int)OrderGetInteger(ORDER_MAGIC) != MagicNumber) return false;
   long type = OrderGetInteger(ORDER_TYPE);
   if(type != record.orderType) return false;
   if(OrderGetString(ORDER_COMMENT) != record.orderComment) return false;
   return true;
}

bool IsExactTrendlinePending(const ulong ticket, const TrendlineLifecycleRecord &record)
{
   return (record.ticket > 0 && ticket == record.ticket && IsTrendlinePendingIdentity(ticket, record));
}

int CountTrendlinePendingIdentity(const TrendlineLifecycleRecord &record, ulong &ticketOut)
{
   ticketOut = 0;
   int matches = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      ulong ticket = OrderGetTicket(i);
      if(!IsTrendlinePendingIdentity(ticket, record)) continue;
      ticketOut = ticket;
      matches++;
   }
   return matches;
}

bool FindExactTrendlinePosition(const TrendlineLifecycleRecord &record, ulong &ticketOut)
{
   ticketOut = 0;
   if(record.ticket == 0 || !HistoryOrderSelect(record.ticket)) return false;
   long positionId = HistoryOrderGetInteger(record.ticket, ORDER_POSITION_ID);
   if(positionId <= 0) return false;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(PositionGetSymbol(i) != _Symbol) continue;
      if((int)PositionGetInteger(POSITION_MAGIC) != MagicNumber) continue;
      if(PositionGetInteger(POSITION_IDENTIFIER) != positionId) continue;
      ticketOut = (ulong)PositionGetInteger(POSITION_TICKET);
      return ticketOut > 0;
   }
   return false;
}

void ResetTrendlinePlacementMetadata()
{
   g_ticket = 0;
   g_armStartTime = 0;
   g_expireAt = 0;
}

bool PrepareWorkingTrendlineTerms(const TrendlineLifecycleRecord &record,
                                  double &entry, double &sl, double &tp, double &vol, string &why)
{
   bool isBuyLimit = (record.orderType == ORDER_TYPE_BUY_LIMIT);
   entry = NormalizePrice(GetTrendlinePriceAtTime(g_trendName, iTime(_Symbol, _Period, 0)));
   if(entry <= 0.0 || !ValidateTradingReadiness(isBuyLimit, why) || !IsLimitPriceValid(entry, isBuyLimit, why)) return false;
   sl=0.0; tp=0.0; vol=0.0;
   double riskRounded=0.0, riskBuffered=0.0;
   int chosenRiskBuffer=0;
   if(!BuildSLFromDistance(entry, isBuyLimit, sl, why) ||
      !ComputeVolumeFromRisk(entry, sl, vol, riskRounded, riskBuffered, chosenRiskBuffer, why) ||
      !ValidateVolumeForBroker(vol, why)) return false;
   int autoTpPts=0; double effNetRR=0.0;
   if(AutoTP_NetRR_Enabled)
   {
      if(!ComputeAutoTP_NetRR(entry, isBuyLimit, vol, riskRounded, riskBuffered, tp, autoTpPts, effNetRR, why)) return false;
   }
   else if(!BuildTPManualFromDistance(entry, isBuyLimit, tp, why)) return false;
   why = "";
   return true;
}

bool PricesMateriallyDiffer(const double left, const double right)
{
   return MathAbs(left - right) > MathMax(_Point * 0.5, 1e-10);
}

bool TrendlinePendingMatchesPreparedTerms(const ulong ticket,
                                          const TrendlineLifecycleRecord &record,
                                          const double entry, const double sl, const double tp,
                                          const double volume)
{
   if(!IsTrendlinePendingIdentity(ticket, record)) return false;
   double volumeTolerance = MathMax(SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP) * 0.5, 1e-10);
   return (!PricesMateriallyDiffer(OrderGetDouble(ORDER_PRICE_OPEN), entry) &&
           !PricesMateriallyDiffer(OrderGetDouble(ORDER_SL), sl) &&
           !PricesMateriallyDiffer(OrderGetDouble(ORDER_TP), tp) &&
           MathAbs(OrderGetDouble(ORDER_VOLUME_INITIAL) - volume) <= volumeTolerance &&
           (datetime)OrderGetInteger(ORDER_TIME_EXPIRATION) == record.expiration);
}

bool ModifyWorkingTrendlinePending(const ulong ticket, const TrendlineLifecycleRecord &record,
                                   const double entry, const double sl, const double tp,
                                   const double volume, bool &volumeChanged, string &why)
{
   volumeChanged = false;
   if(!IsExactTrendlinePending(ticket, record))
   { why = "Exact lifecycle ticket is not observable before maintenance."; return false; }
   double currentVolume = OrderGetDouble(ORDER_VOLUME_INITIAL);
   double volumeTolerance = MathMax(SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP) * 0.5, 1e-10);
   volumeChanged = (MathAbs(currentVolume - volume) > volumeTolerance);
   ENUM_ORDER_TYPE_TIME typeTime = record.expiration > 0 ? ORDER_TIME_SPECIFIED : ORDER_TIME_GTC;
   bool valuesChanged = PricesMateriallyDiffer(OrderGetDouble(ORDER_PRICE_OPEN), entry) ||
                        PricesMateriallyDiffer(OrderGetDouble(ORDER_SL), sl) ||
                        PricesMateriallyDiffer(OrderGetDouble(ORDER_TP), tp) ||
                        ((datetime)OrderGetInteger(ORDER_TIME_EXPIRATION) != record.expiration);
   if(volumeChanged || !valuesChanged) { why = ""; return true; }
   bool modified = trade.OrderModify(ticket, entry, sl, tp, typeTime, record.expiration, 0.0);
   uint retcode = trade.ResultRetcode();
   if(!modified || (retcode != TRADE_RETCODE_DONE && retcode != TRADE_RETCODE_NO_CHANGES))
   { why = "Broker rejected in-place trendline maintenance. retcode=" + (string)trade.ResultRetcode(); return false; }
   if(!IsExactTrendlinePending(ticket, record) ||
      !TrendlinePendingMatchesPreparedTerms(ticket, record, entry, sl, tp, volume))
   { why = "Modified trendline order is not exactly observable; no replacement will be sent."; return false; }
   why = "";
   return true;
}

bool DeleteExactTrendlinePending(const TrendlineLifecycleRecord &record, string &why)
{
   if(record.ticket == 0 || !IsExactTrendlinePending(record.ticket, record))
   { why = "Exact lifecycle pending ticket is not observable for deletion."; return false; }
   bool deleted = trade.OrderDelete(record.ticket);
   if(!deleted || trade.ResultRetcode() != TRADE_RETCODE_DONE)
   { why = "Broker rejected exact lifecycle cancellation. retcode=" + (string)trade.ResultRetcode(); return false; }
   if(OrderSelect(record.ticket))
   { why = "Exact lifecycle deletion was not confirmed absent."; return false; }
   why = "";
   return true;
}

enum ExactReplacementResult
{
   EXACT_REPLACEMENT_ACCEPTED = 0,
   EXACT_REPLACEMENT_CONSUMED = 1,
   EXACT_REPLACEMENT_UNRESOLVED = 2
};

ExactReplacementResult SubmitExactTrendlineReplacement(const TrendlineLifecycleRecord &record,
                                                        const double entry, const double sl,
                                                        const double tp, const double volume,
                                                        ulong &newTicket, string &why)
{
   newTicket = 0;
   ENUM_ORDER_TYPE_TIME typeTime = record.expiration > 0 ? ORDER_TIME_SPECIFIED : ORDER_TIME_GTC;
   bool sendOk = (record.orderType == ORDER_TYPE_BUY_LIMIT)
      ? trade.BuyLimit(volume, entry, _Symbol, sl, tp, typeTime, record.expiration, record.orderComment)
      : trade.SellLimit(volume, entry, _Symbol, sl, tp, typeTime, record.expiration, record.orderComment);
   uint retcode = trade.ResultRetcode();
   ulong resultTicket = (ulong)trade.ResultOrder();
   if(sendOk && IsTradePlacementAccepted(retcode) && resultTicket > 0)
   {
      if(TrendlinePendingMatchesPreparedTerms(resultTicket, record, entry, sl, tp, volume))
      {
         newTicket = resultTicket;
         why = "";
         return EXACT_REPLACEMENT_ACCEPTED;
      }
      why = "Replacement acceptance is ambiguous because the exact result ticket is not observable with all prepared terms.";
      return EXACT_REPLACEMENT_UNRESOLVED;
   }
   ulong observed = 0;
   int visibleMatches = CountTrendlinePendingIdentity(record, observed);
   if(IsDefinitePendingRejectionRetcode(retcode) &&
      resultTicket == 0 && visibleMatches == 0)
   {
      why = "Replacement was definitely rejected and no exact lifecycle order exists.";
      return EXACT_REPLACEMENT_CONSUMED;
   }
   why = "Replacement outcome is ambiguous; manual broker reconciliation is required.";
   return EXACT_REPLACEMENT_UNRESOLVED;
}

bool DeleteObservedExactReplacement(const ulong ticket,
                                    const TrendlineLifecycleRecord &record,
                                    const double entry, const double sl, const double tp,
                                    const double volume, string &why)
{
   if(ticket == 0 || !TrendlinePendingMatchesPreparedTerms(ticket, record, entry, sl, tp, volume))
   { why = "New replacement ticket cannot be exactly verified for cleanup."; return false; }
   bool deleted = trade.OrderDelete(ticket);
   if(!deleted || trade.ResultRetcode() != TRADE_RETCODE_DONE || OrderSelect(ticket))
   { why = "New exact replacement cleanup or absence confirmation failed."; return false; }
   why = "";
   return true;
}

ExactReplacementResult ReplaceExactTrendlinePendingForVolume(TrendlineLifecycleRecord &record,
                                                              const double entry, const double sl,
                                                              const double tp, const double volume,
                                                              string &why)
{
   if(record.generation <= 0 ||
      (record.orderType != ORDER_TYPE_BUY_LIMIT && record.orderType != ORDER_TYPE_SELL_LIMIT) ||
      record.orderComment != TrendlineOrderComment(record.generation))
   {
      why = "Replacement preflight rejected an invalid immutable lifecycle identity.";
      return EXACT_REPLACEMENT_UNRESOLVED;
   }
   TrendlineLifecycleRecord transition = record;
   transition.replacing = true;
   if(!PersistTrendlineLifecycleRecord(record, transition, why)) return EXACT_REPLACEMENT_UNRESOLVED;
   if(!IsExactTrendlinePending(transition.ticket, transition))
   { why = "Original exact lifecycle ticket changed before replacement deletion."; return EXACT_REPLACEMENT_UNRESOLVED; }
   if(!DeleteExactTrendlinePending(transition, why)) return EXACT_REPLACEMENT_UNRESOLVED;
   ulong newTicket = 0;
   ExactReplacementResult outcome = SubmitExactTrendlineReplacement(transition, entry, sl, tp, volume, newTicket, why);
   if(outcome == EXACT_REPLACEMENT_CONSUMED)
   {
      string consumedReason = why;
      TrendlineLifecycleRecord consumed = transition;
      consumed.working = false;
      consumed.replacing = false;
      consumed.ticket = 0;
      if(!PersistTrendlineLifecycleRecord(transition, consumed, why)) return EXACT_REPLACEMENT_UNRESOLVED;
      record = consumed;
      why = consumedReason;
      return EXACT_REPLACEMENT_CONSUMED;
   }
   if(outcome != EXACT_REPLACEMENT_ACCEPTED) return EXACT_REPLACEMENT_UNRESOLVED;
   TrendlineLifecycleRecord replaced = transition;
   replaced.replacing = false;
   replaced.ticket = newTicket;
   if(!PersistTrendlineLifecycleRecord(transition, replaced, why))
   {
      string cleanupWhy = "";
      if(DeleteObservedExactReplacement(newTicket, transition, entry, sl, tp, volume, cleanupWhy))
      {
         TrendlineLifecycleRecord consumed = transition;
         consumed.working = false;
         consumed.replacing = false;
         consumed.ticket = 0;
         PersistTrendlineLifecycleRecord(transition, consumed, cleanupWhy);
         why = "New exact replacement was removed after durable-ticket persistence failed; lifecycle remains fail-closed.";
      }
      else
         why = "New exact replacement persistence and cleanup were not both confirmed; manual broker reconciliation is required.";
      return EXACT_REPLACEMENT_UNRESOLVED;
   }
   record = replaced;
   why = "";
   return EXACT_REPLACEMENT_ACCEPTED;
}

bool CanConsumeLegacyPreflight(const TrendlineLifecycleRecord &record, string &why)
{
   if(!record.legacyPreflight || !TerminalInfoInteger(TERMINAL_CONNECTED))
   { why="Reserved generation has no confirmed broker outcome."; return false; }
   string key=TrendlineLifecycleGlobalKey();
   if(GlobalVariableCheck(key) && GlobalVariableGet(key) >= (double)record.generation)
   { why="A verified cache entry exists for the reserved generation."; return false; }
   if(!HistorySelect(0,TimeCurrent()))
   { why="Cannot verify account order history for the legacy reservation."; return false; }
   for(int i=HistoryOrdersTotal()-1;i>=0;i--)
   {
      ulong ticket=HistoryOrderGetTicket(i);
      if(ticket == 0) { why="Account order history could not be read."; return false; }
      if(HistoryOrderGetString(ticket,ORDER_SYMBOL)==_Symbol &&
         HistoryOrderGetInteger(ticket,ORDER_MAGIC)==MagicNumber &&
         HistoryOrderGetString(ticket,ORDER_COMMENT)==record.orderComment)
      { why="A broker order already references the legacy reservation."; return false; }
   }
   return true;
}

void CancelExactTrendlineLifecyclePending(const string source)
{
   TrendlineLifecycleRecord record;
   string why = "";
   if(!LoadTrendlineLifecycleRecord(record, why) || !record.exists || !record.working) return;
   if(record.replacing)
   { LogTrendlineLifecycle("cancel_unresolved", source, "reason=Replacement transition requires manual broker reconciliation."); return; }
   if(record.ticket > 0)
   {
      if(!IsExactTrendlinePending(record.ticket, record))
      { LogTrendlineLifecycle("cancel_unresolved", source, "reason=Persisted exact ticket is not observable; no other ticket will be substituted."); return; }
   }
   else
   {
      ulong observedTicket = 0;
      int matches = CountTrendlinePendingIdentity(record, observedTicket);
      if(matches > 1)
      { LogTrendlineLifecycle("cancel_unresolved", source, "reason=Multiple lifecycle-identity orders are visible; cancellation is ambiguous."); return; }
      if(matches == 1)
      {
         TrendlineLifecycleRecord observed = record;
         observed.ticket = observedTicket;
         if(!OrderSelect(observedTicket))
         { LogTrendlineLifecycle("cancel_unresolved", source, "reason=Observed lifecycle ticket disappeared before persistence."); return; }
         observed.expiration = (datetime)OrderGetInteger(ORDER_TIME_EXPIRATION);
         if(!PersistTrendlineLifecycleRecord(record, observed, why))
         { LogTrendlineLifecycle("cancel_unresolved", source, "reason=" + why); return; }
         record = observed;
      }
      else
      {
         if(!CanConsumeLegacyPreflight(record,why))
         { LogTrendlineLifecycle("cancel_unresolved", source, why); return; }
         TrendlineLifecycleRecord consumedReserved = record;
         consumedReserved.working = false;
         if(!PersistTrendlineLifecycleRecord(record, consumedReserved, why))
            LogTrendlineLifecycle("disarmed", source, "reason=" + why);
         else
            LogTrendlineLifecycle("consumed", source, "reason=Reserved lifecycle had no broker order to cancel.");
         return;
      }
   }
   if(!DeleteExactTrendlinePending(record, why))
   { LogTrendlineLifecycle("cancel_failed", source, "reason=" + why); return; }
   TrendlineLifecycleRecord consumed = record;
   consumed.working = false;
   consumed.replacing = false;
   if(!PersistTrendlineLifecycleRecord(record, consumed, why))
      LogTrendlineLifecycle("disarmed", source, "reason=" + why);
   else
      LogTrendlineLifecycle("consumed", source, "reason=Exact lifecycle pending order was cancelled.");
}

void MaintainTrendlineLifecycle(const string source, const bool allowNewArm=true)
{
   if(g_trendName == "" || !TrendlineExists(g_trendName)) return;

   TrendlineLifecycleRecord record;
   string why = "";
   if(!LoadTrendlineLifecycleRecord(record, why))
   {
      LogTrendlineLifecycle("disarmed", source, "reason=" + why);
      return;
   }

   if(record.exists && record.working)
   {
      if(!TerminalInfoInteger(TERMINAL_CONNECTED))
      {
         LogTrendlineLifecycle("unresolved", source, "Disconnected. Waiting for broker reconciliation.");
         return;
      }
      if(record.replacing)
      {
         LogTrendlineLifecycle("tracking_failed", source,
                               "reason=An earlier exact delete-confirm-replace transition is unresolved; no automatic retry is allowed.");
         return;
      }
      if(allowNewArm && TrendlineArmGenerationIsValid() &&
         TrendlineArmGeneration > record.blockedGeneration)
      {
         TrendlineLifecycleRecord rejected = record;
         rejected.blockedGeneration = TrendlineArmGeneration;
         if(!PersistTrendlineLifecycleRecord(record, rejected, why))
         {
            LogTrendlineLifecycle("disarmed", source, "reason=" + why);
            return;
         }
         record = rejected;
         LogTrendlineLifecycle("active_rearm_rejected", source,
                               "reason=A higher generation entered during active work is consumed and will not queue.");
      }
      ulong pendingTicket = 0;
      bool hasPending = false;
      if(record.ticket > 0)
      {
         pendingTicket = record.ticket;
         hasPending = IsExactTrendlinePending(pendingTicket, record);
      }
      else
      {
         int identityMatches = CountTrendlinePendingIdentity(record, pendingTicket);
         if(identityMatches > 1)
         {
            LogTrendlineLifecycle("tracking_failed", source,
                                  "reason=Multiple orders match the lifecycle identity; manual broker reconciliation is required.");
            return;
         }
         if(identityMatches == 1)
         {
            TrendlineLifecycleRecord observed = record;
            observed.ticket = pendingTicket;
            if(!OrderSelect(pendingTicket))
            { LogTrendlineLifecycle("tracking_failed", source, "reason=Observed lifecycle ticket disappeared before persistence."); return; }
            observed.expiration = (datetime)OrderGetInteger(ORDER_TIME_EXPIRATION);
            if(!PersistTrendlineLifecycleRecord(record, observed, why))
            { LogTrendlineLifecycle("disarmed", source, "reason=" + why); return; }
            record = observed;
            hasPending = true;
         }
      }
      if(hasPending)
      {
         bool volumeChanged = false;
         bool newBar = IsNewBar();
         double desiredEntry=0.0, desiredSL=0.0, desiredTP=0.0, desiredVolume=0.0;
         if(newBar && !g_trendlineTrackingFailed &&
            (!PrepareWorkingTrendlineTerms(record, desiredEntry, desiredSL, desiredTP, desiredVolume, why) ||
             !ModifyWorkingTrendlinePending(pendingTicket, record, desiredEntry, desiredSL, desiredTP,
                                            desiredVolume, volumeChanged, why)))
         {
            g_trendlineTrackingFailed = true;
            LogTrendlineLifecycle("tracking_failed", source, "reason=" + why + "; keeping the last confirmed pending order.");
            return;
         }
         if(newBar && !g_trendlineTrackingFailed && volumeChanged)
         {
            ExactReplacementResult replaceResult = ReplaceExactTrendlinePendingForVolume(
               record, desiredEntry, desiredSL, desiredTP, desiredVolume, why);
            if(replaceResult == EXACT_REPLACEMENT_CONSUMED)
            { LogTrendlineLifecycle("consumed", source, "reason=" + why + "; a later higher generation is required."); return; }
            if(replaceResult != EXACT_REPLACEMENT_ACCEPTED)
            {
               g_trendlineTrackingFailed = true;
               LogTrendlineLifecycle("tracking_failed", source, "reason=" + why + "; no replacement retry is allowed.");
               return;
            }
            pendingTicket = record.ticket;
         }
         LogTrendlineLifecycle("working", source, "kind=pending ticket=" + (string)pendingTicket);
         return;
      }
      ulong positionTicket = 0;
      if(FindExactTrendlinePosition(record, positionTicket))
      { LogTrendlineLifecycle("working", source, "kind=position ticket=" + (string)positionTicket); return; }
      if(record.ticket == 0 && !CanConsumeLegacyPreflight(record,why))
      { LogTrendlineLifecycle("unresolved", source, why); return; }
      if(record.ticket > 0)
      {
         if(!HistoryOrderSelect(record.ticket))
         { LogTrendlineLifecycle("unresolved", source, "Exact ticket is absent from active orders and history."); return; }
         ENUM_ORDER_STATE state=(ENUM_ORDER_STATE)HistoryOrderGetInteger(record.ticket, ORDER_STATE);
         if(state!=ORDER_STATE_CANCELED && state!=ORDER_STATE_EXPIRED &&
            state!=ORDER_STATE_FILLED && state!=ORDER_STATE_REJECTED)
         { LogTrendlineLifecycle("unresolved", source, "Waiting for final order state."); return; }
         LogTrendlineLifecycle("history", source, "ticket="+(string)record.ticket+" state="+EnumToString(state));
      }
      TrendlineLifecycleRecord completed = record;
      completed.working = false;
      if(!PersistTrendlineLifecycleRecord(record, completed, why))
      { LogTrendlineLifecycle("disarmed", source, "reason=" + why); return; }
      record = completed;
      LogTrendlineLifecycle("consumed", source, "reason=The exact pending intent or resulting position is no longer active.");
   }

   // Desktop-control maintenance may track/complete existing work, but only an
   // explicitly consumed desktop command may enter the new-arm path below.
   if(!allowNewArm) return;

   if(!TrendlineArmGenerationIsValid())
   {
      LogTrendlineLifecycle("disarmed", source,
                            "reason=Set TrendlineArmGeneration to a new positive integer to arm this line.");
      return;
   }

   if(record.exists && TrendlineHighestHandled(record) >= TrendlineArmGeneration)
   {
      LogTrendlineLifecycle("consumed", source,
                            "reason=This arm generation was already used; increase TrendlineArmGeneration to re-arm.");
      return;
   }

   ulong unrelatedPending = 0;
   if(FindAnyPendingLimitForEA(unrelatedPending))
   {
      LogTrendlineLifecycle("blocked_unrelated", source,
                            "reason=Another same-symbol/same-magic pending order exists and is not this lifecycle.");
      return;
   }
   bool manualRearm = record.exists;
   LogTrendlineLifecycle("armed", source,
                         manualRearm
                         ? "event=manually_rearmed; this new generation permits one trade cycle."
                         : "event=armed; this generation permits one trade cycle.");

   // Reserve before calling the broker.  A restart, ambiguous broker response,
   // or persistence uncertainty therefore fails closed rather than duplicating.
   TrendlineLifecycleRecord armed = record;
   armed.exists = true;
   armed.generation = TrendlineArmGeneration;
   armed.blockedGeneration = TrendlineArmGeneration;
   armed.working = true;
   armed.replacing = false;
   armed.ticket = 0;
   armed.expiration = 0;
   armed.orderType = (Direction == TL_BUY_LIMIT ? ORDER_TYPE_BUY_LIMIT : ORDER_TYPE_SELL_LIMIT);
   armed.orderComment = TrendlineOrderComment(TrendlineArmGeneration);
   if(!PersistTrendlineLifecycleRecord(record, armed, why))
   {
      LogTrendlineLifecycle("disarmed", source, "reason=" + why);
      return;
   }

   ResetTrendlinePlacementMetadata();
   if(PlaceOrReplacePendingTrendline())
   {
      TrendlineLifecycleRecord reserved = armed;
      armed.ticket = g_ticket;
      if(OrderSelect(armed.ticket)) armed.expiration = (datetime)OrderGetInteger(ORDER_TIME_EXPIRATION);
      if(!PersistTrendlineLifecycleRecord(reserved, armed, why))
      {
         LogTrendlineLifecycle("disarmed", source, "reason=Accepted order retained, but durable ticket persistence failed: " + why);
         return;
      }
      LogTrendlineLifecycle("working", source,
                            "reason=The one-shot pending-order intent was accepted.");
      return;
   }

   TrendlineLifecycleRecord consumed = armed;
   consumed.working = false;
   if(!PersistTrendlineLifecycleRecord(armed, consumed, why))
   {
      LogTrendlineLifecycle("disarmed", source, "reason=" + why);
      return;
   }
   LogTrendlineLifecycle("consumed", source,
                         "reason=The one-shot pending-order intent was rejected or could not be confirmed.");
}

bool IsTransientPendingRetcode(const uint retcode)
{
   return (retcode == TRADE_RETCODE_REQUOTE ||
           retcode == TRADE_RETCODE_TIMEOUT ||
           retcode == TRADE_RETCODE_PRICE_CHANGED ||
           retcode == TRADE_RETCODE_PRICE_OFF ||
           retcode == TRADE_RETCODE_TOO_MANY_REQUESTS ||
           retcode == TRADE_RETCODE_LOCKED ||
           retcode == TRADE_RETCODE_CONNECTION ||
           retcode == TRADE_RETCODE_MARKET_CLOSED ||
           retcode == TRADE_RETCODE_SERVER_DISABLES_AT ||
           retcode == TRADE_RETCODE_CLIENT_DISABLES_AT);
}

bool IsDefinitePendingRejectionRetcode(const uint retcode)
{
   return (retcode == TRADE_RETCODE_REJECT ||
           retcode == TRADE_RETCODE_INVALID ||
           retcode == TRADE_RETCODE_INVALID_VOLUME ||
           retcode == TRADE_RETCODE_INVALID_PRICE ||
           retcode == TRADE_RETCODE_INVALID_STOPS ||
           retcode == TRADE_RETCODE_TRADE_DISABLED ||
           retcode == TRADE_RETCODE_NO_MONEY ||
           retcode == TRADE_RETCODE_INVALID_EXPIRATION ||
           retcode == TRADE_RETCODE_INVALID_FILL ||
           retcode == TRADE_RETCODE_ONLY_REAL ||
           retcode == TRADE_RETCODE_LIMIT_ORDERS ||
           retcode == TRADE_RETCODE_LIMIT_VOLUME ||
           retcode == TRADE_RETCODE_INVALID_ORDER ||
           retcode == TRADE_RETCODE_LIMIT_POSITIONS);
}

bool PlaceOrReplacePendingLimitAtEntry(const bool isBuyLimit,
                                       const double rawEntry,
                                       const bool allowReplace,
                                       const string orderComment,
                                       string &why)
{
   g_lastPendingFailureStructural = false;
   g_lastPendingAcceptanceMismatch = false;
   g_lastPendingBrokerAttempted = false;
   bool standardFx=false;
   if(!ResolveStandardFXPreset(standardFx,why))
   { g_lastPendingFailureStructural=true; Print(EA_COMMENT,": ",why); return false; }
   if(rawEntry <= 0.0)
   {
      g_lastPendingFailureStructural = true;
      why = "Invalid manual entry price (must be > 0).";
      Print(EA_COMMENT, ": ", why, " rawEntry=", DoubleToString(rawEntry, 8));
      return false;
   }

   double entry = NormalizePrice(rawEntry);
   if(entry <= 0.0)
   {
      g_lastPendingFailureStructural = true;
      why = "Normalized entry price is invalid/non-positive.";
      Print(EA_COMMENT, ": ", why);
      return false;
   }

   if(!allowReplace && g_ticket > 0)
   {
      if(IsPendingLimitTicketMatching(g_ticket, isBuyLimit, entry, orderComment)) return true;
      g_ticket = 0;
   }

   double sl=0.0, tp=0.0, vol=0.0, riskRounded=0.0, riskBuffered=0.0;
   int chosenRiskBuffer=0;

   if(!ValidateTradingReadiness(isBuyLimit, why))
   {
      Print(EA_COMMENT, ": Pending limit trade-readiness preflight blocked. ", why);
      return false;
   }

   if(!IsLimitPriceValid(entry, isBuyLimit, why, !allowReplace))
   {
      g_lastPendingFailureStructural = (why != "Bid/Ask not available.");
      Print(EA_COMMENT, ": Wrong-side/too-close limit price. ", why,
            " entry=", DoubleToString(entry, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)));
      return false;
   }

   if(!BuildSLFromDistance(entry, isBuyLimit, sl, why, !allowReplace))
   {
      g_lastPendingFailureStructural = true;
      Print(EA_COMMENT, ": Failed to build SL. ", why);
      return false;
   }

   if(!ComputeVolumeFromRisk(entry, sl, vol, riskRounded, riskBuffered, chosenRiskBuffer, why))
   {
      g_lastPendingFailureStructural = true;
      Print(EA_COMMENT, ": Risk sizing failure. ", why);
      return false;
   }
   if(!ValidateVolumeForBroker(vol, why))
   {
      g_lastPendingFailureStructural = true;
      Print(EA_COMMENT, ": Broker volume preflight failed. ", why);
      return false;
   }

   int autoTpPts=0;
   double effNetRR=0.0;
   if(AutoTP_NetRR_Enabled)
   {
      if(!ComputeAutoTP_NetRR(entry, isBuyLimit, vol, riskRounded, riskBuffered, tp, autoTpPts, effNetRR, why, false, !allowReplace))
      {
         g_lastPendingFailureStructural = true;
         Print(EA_COMMENT, ": Failed to build AutoTP. ", why);
         return false;
      }
   }
   else
   {
      if(!BuildTPManualFromDistance(entry, isBuyLimit, tp, why))
      {
         g_lastPendingFailureStructural = true;
         Print(EA_COMMENT, ": Failed to build manual TP (possibly too close). ", why);
         return false;
      }
   }

   if(allowReplace) CancelAllPendingByMagic();

   ENUM_ORDER_TYPE_TIME tt = ORDER_TIME_GTC;
   datetime exp = 0;
   bool trendline = StringFind(orderComment,"TL")==0;
   if(PendingMinutes(trendline) > 0)
   {
      if(g_armStartTime <= 0) g_armStartTime = TimeCurrent();
      if(g_expireAt <= 0) g_expireAt = ComputeExpireAt(trendline);
      tt = ORDER_TIME_SPECIFIED;
      exp = g_expireAt;
   }

   MqlTick liveTick;
   bool hasLiveTick = SymbolInfoTick(_Symbol, liveTick);
   Print(EA_COMMENT,
         ": mode=standard_limit preflight symbol=", _Symbol,
         " side=", (isBuyLimit ? "buy" : "sell"),
         " entry=", DoubleToString(entry, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " live_bid=", DoubleToString(hasLiveTick ? liveTick.bid : 0.0, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " live_ask=", DoubleToString(hasLiveTick ? liveTick.ask : 0.0, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " sl=", DoubleToString(sl, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " tp=", DoubleToString(tp, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " volume=", DoubleToString(vol, 8),
         " risk=", DoubleToString(riskRounded, 2),
         " expiration=", TimeToString(exp, TIME_DATE | TIME_SECONDS));

   bool sendOk=false;
   g_lastPendingBrokerAttempted = true;
   if(isBuyLimit) sendOk = trade.BuyLimit(vol, entry, _Symbol, sl, tp, tt, exp, orderComment);
   else           sendOk = trade.SellLimit(vol, entry, _Symbol, sl, tp, tt, exp, orderComment);

   uint retcode = trade.ResultRetcode();
   ulong orderTicket = (ulong)trade.ResultOrder();
   bool accepted = IsTradePlacementAccepted(retcode) && orderTicket > 0;
   Print(EA_COMMENT, ": mode=standard_limit broker_result retcode=", retcode,
         " description=", trade.ResultRetcodeDescription(),
         " order=", (string)orderTicket,
         " sendOk=", (sendOk ? "true" : "false"));
   if(!sendOk || !accepted)
   {
      g_lastPendingFailureStructural = !IsTransientPendingRetcode(retcode);
      why = g_lastPendingFailureStructural
         ? "Broker/server rejected pending placement with a non-retryable result."
         : "Transient broker/transport failure while placing the pending order.";
      Print(EA_COMMENT, ": Pending limit placement failed. retcode=", retcode,
            " (", trade.ResultRetcodeDescription(), ")",
            ", order=", (string)orderTicket,
            ", sendOk=", (sendOk ? "true" : "false"));
      return false;
   }

   ulong observedTicket = 0;
   if(IsPendingLimitTicketMatching(orderTicket, isBuyLimit, entry, orderComment))
      observedTicket = orderTicket;
   else if(StringFind(orderComment, "TDE:") != 0)
      FindMatchingPendingLimit(isBuyLimit, entry, orderComment, observedTicket);
   if(observedTicket == 0)
   {
      g_lastPendingAcceptanceMismatch = true;
      why = "Broker reported accepted order ticket " + (string)orderTicket +
            " but no matching pending order is observable; automatic retry is blocked to prevent a duplicate.";
      Print(EA_COMMENT, ": mode=standard_limit outcome=accepted_not_observable ", why);
      return false;
   }

   g_ticket = observedTicket;
   why = "";
   Print(EA_COMMENT, ": mode=standard_limit outcome=confirmed_pending order=", (string)g_ticket,
         " symbol=", _Symbol, " magic=", IntegerToString(MagicNumber));
   return true;
}

bool PlacePendingStandardLimit()
{
   bool isBuyLimit = (StandardLimitSide == STD_BUY_LIMIT);
   string why="";
   bool placed = PlaceOrReplacePendingLimitAtEntry(isBuyLimit, StandardLimitEntryPrice, false, EA_COMMENT, why);
   g_standardLimitLastReason = why;
   return placed;
}

void ArmStandardLimitPlacementWindow()
{
   if(g_armStartTime <= 0) g_armStartTime = TimeCurrent();
   if(PendingMinutes(false) > 0 && g_expireAt <= 0)
      g_expireAt = ComputeExpireAt();
}

int StandardLimitRetryDelaySeconds(const int completedAttempts)
{
   int delaySeconds = 2;
   for(int i = 1; i < completedAttempts; i++)
   {
      delaySeconds *= 2;
      if(delaySeconds >= STANDARD_LIMIT_MAX_BACKOFF_SECONDS)
         return STANDARD_LIMIT_MAX_BACKOFF_SECONDS;
   }
   return (int)MathMin(delaySeconds, STANDARD_LIMIT_MAX_BACKOFF_SECONDS);
}

void AdoptObservedStandardLimit(const ulong ticket, const string source)
{
   g_ticket = ticket;
   g_standardLimitPlacementConfirmed = true;
   if(OrderSelect(ticket))
   {
      datetime setupTime = (datetime)OrderGetInteger(ORDER_TIME_SETUP);
      datetime expiration = (datetime)OrderGetInteger(ORDER_TIME_EXPIRATION);
      if(setupTime > 0) g_armStartTime = setupTime;
      if(expiration > 0) g_expireAt = expiration;
   }
   Print(EA_COMMENT, ": mode=standard_limit outcome=confirmed_existing source=", source,
         " order=", (string)ticket, " symbol=", _Symbol,
         " magic=", IntegerToString(MagicNumber));
}

void MaintainStandardLimit(const string source)
{
   if(UsePriceDistanceInputs) return;
   if(!StandardLimitShouldBeActive()) return;
   if(g_standardLimitStructuralBlock ||
      g_standardLimitAcceptanceMismatch ||
      g_standardLimitExpired)
      return;

   if(InPosition())
   {
      CancelAllPendingByMagic();
      g_standardLimitPlacementConfirmed = true;
      Print(EA_COMMENT, ": mode=standard_limit outcome=blocked_one_trade_rule source=", source,
            " reason=An open position exists for this symbol.");
      return;
   }

   ArmStandardLimitPlacementWindow();
   if(PendingAgeExpired() || (g_expireAt > 0 && TimeCurrent() >= g_expireAt))
   {
      CancelAllPendingByMagic();
      g_standardLimitExpired = true;
      Print(EA_COMMENT, ": mode=standard_limit outcome=expired source=", source,
            " reason=The placement window expired; load a new .set to arm another attempt.");
      return;
   }

   bool isBuyLimit = (StandardLimitSide == STD_BUY_LIMIT);
   double entry = NormalizePrice(StandardLimitEntryPrice);
   ulong matchingTicket = 0;
   if(FindMatchingPendingLimit(isBuyLimit, entry, EA_COMMENT, matchingTicket))
   {
      if(!g_standardLimitPlacementConfirmed || g_ticket != matchingTicket)
         AdoptObservedStandardLimit(matchingTicket, source);
      return;
   }

   if(g_standardLimitPlacementConfirmed || g_ticket > 0)
   {
      g_standardLimitAcceptanceMismatch = true;
      Print(EA_COMMENT, ": mode=standard_limit outcome=previously_confirmed_not_observable source=", source,
            " order=", (string)g_ticket,
            " reason=Automatic replacement is blocked to prevent a duplicate; inspect MT5 Orders/History and load a new .set if needed.");
      return;
   }

   datetime now = TimeCurrent();
   if(g_standardLimitNextAttemptAt > 0 && now < g_standardLimitNextAttemptAt) return;
   if(g_standardLimitAttemptCount >= STANDARD_LIMIT_MAX_ATTEMPTS)
   {
      g_standardLimitStructuralBlock = true;
      Print(EA_COMMENT, ": mode=standard_limit outcome=retry_exhausted source=", source,
            " attempts=", IntegerToString(g_standardLimitAttemptCount),
            " reason=", g_standardLimitLastReason,
            " action=Load a corrected/new .set after resolving trading readiness or transport.");
      return;
   }

   ulong otherPendingTicket = 0;
   if(FindAnyPendingLimitForEA(otherPendingTicket))
   {
      g_standardLimitStructuralBlock = true;
      Print(EA_COMMENT, ": mode=standard_limit outcome=blocked_nonmatching_pending source=", source,
            " order=", (string)otherPendingTicket,
            " reason=Another pending limit with this symbol/magic exists; automatic placement is blocked to prevent a duplicate.");
      return;
   }

   g_standardLimitAttemptCount++;
   MqlTick liveTick;
   bool hasLiveTick = SymbolInfoTick(_Symbol, liveTick);
   Print(EA_COMMENT,
         ": mode=standard_limit attempt source=", source,
         " attempt=", IntegerToString(g_standardLimitAttemptCount),
         "/", IntegerToString(STANDARD_LIMIT_MAX_ATTEMPTS),
         " symbol=", _Symbol,
         " side=", (isBuyLimit ? "buy" : "sell"),
         " entry=", DoubleToString(entry, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " live_bid=", DoubleToString(hasLiveTick ? liveTick.bid : 0.0, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)),
         " live_ask=", DoubleToString(hasLiveTick ? liveTick.ask : 0.0, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS)));

   if(PlacePendingStandardLimit())
   {
      g_standardLimitPlacementConfirmed = true;
      g_standardLimitNextAttemptAt = 0;
      return;
   }
   if(g_lastPendingAcceptanceMismatch)
   {
      g_standardLimitAcceptanceMismatch = true;
      Print(EA_COMMENT, ": mode=standard_limit outcome=accepted_not_observable source=", source,
            " reason=", g_standardLimitLastReason);
      return;
   }
   if(g_lastPendingFailureStructural)
   {
      g_standardLimitStructuralBlock = true;
      Print(EA_COMMENT, ": mode=standard_limit outcome=structural_block source=", source,
            " reason=", g_standardLimitLastReason,
            " action=Correct the limit price/settings and load a new .set; this EA will not retry this invalid request.");
      return;
   }

   if(g_standardLimitAttemptCount >= STANDARD_LIMIT_MAX_ATTEMPTS)
   {
      g_standardLimitStructuralBlock = true;
      Print(EA_COMMENT, ": mode=standard_limit outcome=retry_exhausted source=", source,
            " attempts=", IntegerToString(g_standardLimitAttemptCount),
            " reason=", g_standardLimitLastReason,
            " action=Resolve the readiness/transport problem and load a new .set.");
      return;
   }

   int delaySeconds = StandardLimitRetryDelaySeconds(g_standardLimitAttemptCount);
   g_standardLimitNextAttemptAt = now + delaySeconds;
   Print(EA_COMMENT, ": mode=standard_limit outcome=retry_scheduled source=", source,
         " attempt=", IntegerToString(g_standardLimitAttemptCount),
         " next_attempt_seconds=", IntegerToString(delaySeconds),
         " reason=", g_standardLimitLastReason);
}

void RefreshTrendlineNameFromInputs()
{
   g_trendName = TrendlineObjectName;
}

// Central gating logic:
// - OrdersEnabled must be true
// - For trendline strategy, TrendlineObjectName must reference an existing trendline object
bool TrendlineShouldBeActive()
{
   if(!OrdersEnabled) return false;
   if(Strategy != STRAT_TRENDLINE_LIMIT) return false;
   if(g_trendName == "") return false;
   if(!TrendlineExists(g_trendName)) return false;
   return true;
}

bool StandardLimitShouldBeActive()
{
   if(!OrdersEnabled) return false;
   if(Strategy != STRAT_STANDARD_LIMIT) return false;
   if(StandardLimitEntryPrice <= 0.0) return false;
   return true;
}

// ---------- Pepperstone spread export helpers ----------
string TrimText(string value)
{
   StringTrimLeft(value);
   StringTrimRight(value);
   return value;
}

string NormalizePepperstoneSpreadSymbol(const string rawSymbol)
{
   string symbol = TrimText(rawSymbol);
   StringToUpper(symbol);
   return symbol;
}

bool IsAlphaNumericChar(const ushort ch)
{
   if(ch >= 48 && ch <= 57) return true;
   if(ch >= 65 && ch <= 90) return true;
   if(ch >= 97 && ch <= 122) return true;
   return false;
}

bool IsPepperstoneSpreadSuffix(const string suffix)
{
   if(suffix == "") return false;
   ushort first = StringGetCharacter(suffix, 0);
   return !IsAlphaNumericChar(first);
}

string ExtractPepperstoneChartSuffix()
{
   string chartSymbol = TrimText(_Symbol);
   int baseLength = 6;
   if(StringLen(chartSymbol) <= baseLength) return "";
   string suffix = StringSubstr(chartSymbol, baseLength);
   if(!IsPepperstoneSpreadSuffix(suffix)) return "";
   return suffix;
}

bool TrySelectPepperstoneSpreadSymbol(const string requestedSymbol, const string candidate, string &resolvedSymbol)
{
   if(candidate == "") return false;
   if(!SymbolSelect(candidate, true)) return false;
   resolvedSymbol = candidate;
   Print(EA_COMMENT, ": Pepperstone spread export resolved ", requestedSymbol, " -> ", resolvedSymbol);
   return true;
}

string ResolvePepperstoneSpreadSymbol(const string rawSymbol)
{
   string exactSymbol = TrimText(rawSymbol);
   if(exactSymbol == "") return "";

   string requestedSymbol = exactSymbol;
   StringToUpper(requestedSymbol);

   string resolvedSymbol = "";

   if(TrySelectPepperstoneSpreadSymbol(requestedSymbol, exactSymbol, resolvedSymbol))
      return resolvedSymbol;
   if(exactSymbol != requestedSymbol && TrySelectPepperstoneSpreadSymbol(requestedSymbol, requestedSymbol, resolvedSymbol))
      return resolvedSymbol;

   int requestedLen = StringLen(requestedSymbol);
   if(requestedLen <= 0) return "";

   string chartSuffix = ExtractPepperstoneChartSuffix();
   if(chartSuffix != "")
   {
      string inferredSymbol = requestedSymbol + chartSuffix;
      if(inferredSymbol != exactSymbol && inferredSymbol != requestedSymbol)
      {
         if(TrySelectPepperstoneSpreadSymbol(requestedSymbol, inferredSymbol, resolvedSymbol))
            return resolvedSymbol;
      }
   }

   int total = SymbolsTotal(false);
   for(int i = 0; i < total; i++)
   {
      string candidate = SymbolName(i, false);
      if(StringLen(candidate) <= requestedLen) continue;
      if(StringSubstr(candidate, 0, requestedLen) != requestedSymbol) continue;
      string suffix = StringSubstr(candidate, requestedLen);
      if(!IsPepperstoneSpreadSuffix(suffix)) continue;
      if(TrySelectPepperstoneSpreadSymbol(requestedSymbol, candidate, resolvedSymbol))
         return resolvedSymbol;
   }

   return "";
}

string JsonEscape(const string value)
{
   string result = "";
   int len = StringLen(value);
   for(int i = 0; i < len; i++)
   {
      ushort ch = StringGetCharacter(value, i);
      if(ch == 34) result += "\\\"";
      else if(ch == 92) result += "\\\\";
      else if(ch == 10) result += "\\n";
      else if(ch == 13) result += "\\r";
      else if(ch == 9) result += "\\t";
      else result += StringSubstr(value, i, 1);
   }
   return result;
}

// ---------- Separate desktop Trader control ----------
struct DesktopTraderCommand
{
   int      protocolVersion;
   string   instanceId;
   string   commandId;
   string   action;
   datetime createdAt;
};

struct DesktopTraderResult
{
   string commandId;
   string action;
   string outcome;
   string reason;
   uint   retcode;
   ulong  ticket;
   string orderComment;
};

string desktopReconciliationNote = "";
string desktopReconciliationWhy = "";

int SafeTraderControlRefreshMs()
{
   if(TraderControlWindowRefreshMs < 100) return 100;
   if(TraderControlWindowRefreshMs > 5000) return 5000;
   return TraderControlWindowRefreshMs;
}

string TraderControlNamespace()
{
   return "TraderControl.v1." + g_traderControlInstanceId;
}

string TraderControlStatusFile(){ return TraderControlNamespace() + ".status.json"; }
string TraderControlCommandFile(){ return TraderControlNamespace() + ".command.json"; }
string TraderControlResultFile(){ return TraderControlNamespace() + ".result.json"; }
string TraderControlGateFile(){ return TraderControlNamespace() + ".command-gate.lck"; }
string TraderControlActiveTrendlineFile(){ return TraderControlNamespace() + ".active-trendline.txt"; }
string TraderControlInFlightFile(){ return TraderControlNamespace() + ".in-flight"; }
string DesktopOutcomeFile(const string id){ return TraderControlNamespace() + ".outcome." + id + ".txt"; }
string TraderControlConsumedFile(const string commandId)
{
   return TraderControlNamespace() + ".consumed." + commandId + ".json";
}

string TraderControlInstanceId()
{
   string identity = AccountInfoString(ACCOUNT_SERVER) + "|" +
                     (string)AccountInfoInteger(ACCOUNT_LOGIN) + "|" +
                     (string)ChartID() + "|" + _Symbol + "|" +
                     IntegerToString(MagicNumber);
   return ShortStableFingerprint(identity);
}

string TraderControlOwnerId()
{
   string identity = TerminalInfoString(TERMINAL_DATA_PATH) + "|" +
                     AccountInfoString(ACCOUNT_SERVER) + "|" +
                     (string)AccountInfoInteger(ACCOUNT_LOGIN) + "|" +
                     (string)ChartID();
   return ShortStableFingerprint(identity);
}

bool TraderControlTerminalProcessIdentity(uint &processId,
                                          long &creationTime,
                                          string &why)
{
   processId = GetCurrentProcessId();
   creationTime = 0;
   long exitTime = 0;
   long kernelTime = 0;
   long userTime = 0;
   long processHandle = GetCurrentProcess();
   if(processId == 0 || processHandle == 0)
   {
      why = "Could not obtain the owning MT5 process identity.";
      return false;
   }
   ResetLastError();
   if(!GetProcessTimes(processHandle, creationTime, exitTime, kernelTime, userTime))
   {
      why = "GetProcessTimes failed for the owning MT5 process. error=" +
            IntegerToString(GetLastError());
      creationTime = 0;
      return false;
   }
   if(creationTime <= 0)
   {
      why = "The owning MT5 process creation time is invalid.";
      creationTime = 0;
      return false;
   }
   why = "";
   return true;
}

string TraderControlCommonFilesPath()
{
   string common = TerminalInfoString(TERMINAL_COMMONDATA_PATH);
   if(common == "") return "";
   return common + "\\Files";
}

string TraderControlQuoteArg(const string value)
{
   string escaped = value;
   StringReplace(escaped, "\"", "\\\"");
   return "\"" + escaped + "\"";
}

string TraderControlDirectoryName(const string path)
{
   string normalized = path;
   StringReplace(normalized, "/", "\\");
   for(int i = StringLen(normalized) - 1; i >= 0; i--)
      if(StringGetCharacter(normalized, i) == 92)
         return StringSubstr(normalized, 0, i);
   return "";
}

bool TraderControlConfiguredFileExists(const string path)
{
   ResetLastError();
   uint attributes = GetFileAttributesW(path);
   return (attributes != TRADER_CONTROL_INVALID_FILE_ATTRIBUTES &&
           (attributes & TRADER_CONTROL_FILE_ATTRIBUTE_DIRECTORY) == 0);
}

string TraderControlLaunchExecutable(const string configured)
{
   string executable = TrimText(configured);
   string lower = executable;
   StringToLower(lower);
   const string consoleName = "python.exe";
   int length = StringLen(executable);
   int consoleLength = StringLen(consoleName);
   if(length >= consoleLength && StringSubstr(lower, length - consoleLength) == consoleName)
   {
      string windowed = StringSubstr(executable, 0, length - consoleLength) + "pythonw.exe";
      if(TraderControlConfiguredFileExists(windowed)) return windowed;
   }
   return executable;
}

bool VerifyCommonText(const string fileName, const string contents, string &why)
{
   ResetLastError();
   int handle = FileOpen(fileName, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ);
   if(handle == INVALID_HANDLE)
   { why = "Could not reopen FILE_COMMON record " + fileName + " for verification."; return false; }
   int size = (int)FileSize(handle);
   string verified = (size > 0 ? FileReadString(handle, size) : "");
   FileClose(handle);
   if(verified != contents)
   { why = "FILE_COMMON verification mismatch for " + fileName + "."; return false; }
   why = "";
   return true;
}

bool WriteVerifiedCommonText(const string fileName, const string contents, string &why)
{
   ResetLastError();
   int handle = FileOpen(fileName, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ);
   if(handle == INVALID_HANDLE)
   { why = "Could not open FILE_COMMON record " + fileName + ". error=" + IntegerToString(GetLastError()); return false; }
   ResetLastError();
   uint written = FileWriteString(handle, contents);
   int writeError = GetLastError();
   FileFlush(handle);
   int flushError = GetLastError();
   FileClose(handle);
   if(written != (uint)StringLen(contents) || writeError != 0 || flushError != 0)
   { why = "FILE_COMMON write/flush failed for " + fileName + "."; return false; }
   return VerifyCommonText(fileName, contents, why);
}

string TraderControlTemporarySnapshotFile(const string fileName)
{
   return fileName + ".publish." + (string)GetTickCount64() + ".tmp";
}

bool PublishVerifiedCommonSnapshot(const string fileName, const string contents, string &why, const string owner="")
{
   string temporary = TraderControlTemporarySnapshotFile(fileName)+owner;
   if(!WriteVerifiedCommonText(temporary, contents, why)) return false;

   ResetLastError();
   if(FileMove(temporary, FILE_COMMON, fileName, FILE_COMMON | FILE_REWRITE))
      return VerifyCommonText(fileName, contents, why);
   int moveError = GetLastError();
   FileDelete(temporary, FILE_COMMON);
   why = "Could not atomically replace FILE_COMMON status snapshot. error=" + IntegerToString(moveError);
   return false;
}

void ReportDesktopStatusPublication(const bool succeeded, const string why)
{
   static bool lastFailed = false;
   static string lastFailure = "";
   if(succeeded)
   {
      if(lastFailed)
         Print(EA_COMMENT, ": desktop control status publication recovered.");
      lastFailed = false;
      lastFailure = "";
      return;
   }
   if(!lastFailed || why != lastFailure)
      Print(EA_COMMENT, ": desktop control status publication failed: ", why);
   lastFailed = true;
   lastFailure = why;
}


// Keep a terminal-wide observation independent of chart or desktop-launch settings.
void PublishDesktopAccount(const bool force=false)
{
   if(g_traderControlTerminalPid == 0 || g_traderControlTerminalCreationTime <= 0) return;
   static ulong lastPublished = 0;
   ulong observed = GetTickCount64();
   if(!force && lastPublished != 0 && observed-lastPublished < 1000) return;
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   if(login <= 0 || server == "" || login != AccountInfoInteger(ACCOUNT_LOGIN) ||
      server != AccountInfoString(ACCOUNT_SERVER)) return;

   string path = "MT5DesktopAccount." + (string)g_traderControlTerminalPid + "." + (string)g_traderControlTerminalCreationTime + ".trader.json";
   string pending = path + "." + (string)ChartID() + "." + (string)observed + ".tmp";
   int file = FileOpen(pending, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON, 0, CP_UTF8);
   if(file == INVALID_HANDLE) return;
   string payload = "{\"login\":" + (string)login + ",\"server\":\"" + JsonEscape(server) +
                    "\",\"observed_ms\":" + (string)observed + "}";
   uint written = FileWriteString(file,payload);
   FileFlush(file);
   FileClose(file);
   if(written > 0 && FileMove(pending,FILE_COMMON,path,FILE_COMMON | FILE_REWRITE))
      lastPublished = observed;
   else
      FileDelete(pending,FILE_COMMON);
}


bool LifecycleExposure(string &orders, string &positions)
{
   int orderCount=OrdersTotal(), positionCount=PositionsTotal();
   if(orderCount<0 || orderCount>1024 || positionCount<0 || positionCount>1024) return false;
   orders="["; positions="[";
   for(int i=0; i<orderCount; ++i)
   {
      ulong ticket=OrderGetTicket(i);
      if(ticket==0) return false;
      orders+=(i>0 ? "," : "")+"\""+(string)ticket+"\"";
   }
   for(int i=0; i<positionCount; ++i)
   {
      ulong ticket=PositionGetTicket(i);
      long identifier=0;
      if(ticket==0 || !PositionGetInteger(POSITION_IDENTIFIER,identifier) || identifier<=0) return false;
      positions+=(i>0 ? "," : "")+"\""+(string)identifier+"\"";
   }
   orders+="]"; positions+="]";
   return orderCount==OrdersTotal() && positionCount==PositionsTotal();
}

bool LifecycleDeals(const datetime first, const datetime last, string &deals)
{
   if(first<=0 || last<=first || !HistorySelect(first,last)) return false;
   int count=HistoryDealsTotal();
   if(count<0 || count>2048) return false;
   deals="[";
   bool comma=false;
   for(int i=0; i<count; ++i)
   {
      ulong ticket=HistoryDealGetTicket(i);
      long type=0, entry=0, position=0, order=0, stamp=0, reason=0;
      if(ticket==0 || !HistoryDealGetInteger(ticket,DEAL_TYPE,type)) return false;
      if(type!=DEAL_TYPE_BUY && type!=DEAL_TYPE_SELL) continue;
      string symbol;
      double price=0, volume=0, stop=0, target=0;
      if(!HistoryDealGetString(ticket,DEAL_SYMBOL,symbol) || symbol=="" ||
         !HistoryDealGetInteger(ticket,DEAL_ENTRY,entry) ||
         !HistoryDealGetInteger(ticket,DEAL_POSITION_ID,position) || position<=0 ||
         !HistoryDealGetInteger(ticket,DEAL_ORDER,order) || order<=0 ||
         !HistoryDealGetInteger(ticket,DEAL_TIME_MSC,stamp) || stamp<=0 ||
         !HistoryDealGetInteger(ticket,DEAL_REASON,reason) ||
         !HistoryDealGetDouble(ticket,DEAL_PRICE,price) || !MathIsValidNumber(price) || price<=0 ||
         !HistoryDealGetDouble(ticket,DEAL_VOLUME,volume) || !MathIsValidNumber(volume) || volume<=0)
         return false;
      if(entry==DEAL_ENTRY_IN &&
         (!HistoryDealGetDouble(ticket,DEAL_SL,stop) || !MathIsValidNumber(stop) || stop<0 ||
          !HistoryDealGetDouble(ticket,DEAL_TP,target) || !MathIsValidNumber(target) || target<0))
         return false;
      if(comma) deals+=",";
      comma=true;
      deals+="{\"id\":\""+(string)ticket+"\",\"position\":\""+(string)position+
             "\",\"order\":\""+(string)order+"\",\"symbol\":\""+JsonEscape(symbol)+
             "\",\"side\":\""+(type==DEAL_TYPE_BUY ? "buy" : "sell")+
             "\",\"entry\":"+(string)entry+",\"time_ms\":"+(string)stamp+
             ",\"reason\":"+(string)reason+",\"price\":\""+DoubleToString(price,10)+
             "\",\"volume\":\""+DoubleToString(volume,8)+
             "\",\"sl\":\""+DoubleToString(stop,10)+"\",\"tp\":\""+DoubleToString(target,10)+"\"}";
   }
   deals+="]";
   return count==HistoryDealsTotal();
}

// The same Trader timer publishes this read-only view alongside its account
// observation. An incomplete sample replaces prior evidence immediately.
void PublishDesktopLifecycle()
{
   static ulong lastAttempt=0;
   ulong now=GetTickCount64();
   if(lastAttempt!=0 && now-lastAttempt<12000) return;
   if(g_traderControlTerminalPid==0 || g_traderControlTerminalCreationTime<=0) return;
   lastAttempt=now;
   long login=AccountInfoInteger(ACCOUNT_LOGIN);
   string server=AccountInfoString(ACCOUNT_SERVER);
   string lower=server;
   StringToLower(lower);
   string mode=PlanAccountMode();
   if(login<=0 || mode=="" || StringFind(lower,"pepperstone")!=0) return;
   datetime utc=TimeGMT(), last=TimeTradeServer();
   datetime first=last-35*86400;
   string orders="[]", positions="[]", deals="[]", checkOrders, checkPositions;
   bool complete=TerminalInfoInteger(TERMINAL_CONNECTED) && utc>0 &&
                 LifecycleExposure(orders,positions) && LifecycleDeals(first,last,deals) &&
                 LifecycleExposure(checkOrders,checkPositions) && orders==checkOrders &&
                 positions==checkPositions && TerminalInfoInteger(TERMINAL_CONNECTED) &&
                 login==AccountInfoInteger(ACCOUNT_LOGIN) && server==AccountInfoString(ACCOUNT_SERVER) &&
                 mode==PlanAccountMode();
   string payload="{\"schema\":1,\"login\":"+(string)login+",\"server\":\""+JsonEscape(server)+
                  "\",\"mode\":\""+mode+"\",\"sampled_at\":"+IntegerToString((long)utc)+
                  ",\"pid\":"+(string)g_traderControlTerminalPid+
                  ",\"created\":"+(string)g_traderControlTerminalCreationTime+
                  ",\"observed_ms\":"+(string)now+
                  ",\"complete\":"+(complete ? "true" : "false")+
                  ",\"since_ms\":"+(string)((long)first*1000)+
                  ",\"through_ms\":"+(string)((long)last*1000)+
                  ",\"orders\":"+(complete ? orders : "[]")+
                  ",\"positions\":"+(complete ? positions : "[]")+
                  ",\"deals\":"+(complete ? deals : "[]")+"}";
   string path="LTT.Trader."+FileNameOnly(TerminalInfoString(TERMINAL_DATA_PATH))+".lifecycle.json";
   string why="";
   PublishVerifiedCommonSnapshot(path,payload,why,"."+ (string)ChartID());
}

bool TraderControlAccountMatches()
{
   return g_traderControlAccountLogin == AccountInfoInteger(ACCOUNT_LOGIN) &&
          g_traderControlAccountServer == AccountInfoString(ACCOUNT_SERVER);
}

bool WriteDesktopTraderStatus()
{
   if(!UseDesktopTraderControls || g_traderControlInstanceId == "") return true;
   datetime now = TimeGMT();
   string payload = "{";
   payload += "\"attachment_id\":\"" + g_traderControlAttachment + "\",";
   payload += "\"account_login\":" + (string)g_traderControlAccountLogin + ",";
   payload += "\"account_server\":\"" + JsonEscape(g_traderControlAccountServer) + "\",";
   payload += "\"chart_id\":" + (string)ChartID() + ",";
   payload += "\"connected\":" + (TerminalInfoInteger(TERMINAL_CONNECTED) ? "true" : "false") + ",";
   payload += "\"control_ready\":" + (g_traderControlReady && TraderControlAccountMatches() ? "true" : "false") + ",";
   payload += "\"plan_protocol\":1,\"plan_id\":\""+JsonEscape(offeredId)+"\",\"plan_action\":\""+JsonEscape(offeredAction)+"\",";
   string reason=FileIsExist(TraderControlInFlightFile(),FILE_COMMON) ? DesktopReconciliationBlock() : offeredReason;
   payload += "\"reconciliation_note\":\""+JsonEscape(desktopReconciliationNote)+"\",";
   payload += "\"reconciliation_id\":\""+JsonEscape(ReadDesktopRecord(TraderControlInFlightFile(),64))+"\",";
   payload += "\"reconciliation_protocol\":1,";
   payload += "\"plan_context\":\""+JsonEscape(offeredContext)+"\",\"plan_hash\":\""+offeredHash+"\",\"plan_reason\":\""+JsonEscape(reason)+"\",";
   payload += "\"terminal_data_path\":\""+JsonEscape(TerminalInfoString(TERMINAL_DATA_PATH))+"\",\"account_mode\":\""+PlanAccountMode()+"\",";
   payload += "\"ea_version\":\"" + EA_VERSION + "\",";
   payload += "\"fresh_for_seconds\":" + IntegerToString(TRADER_CONTROL_STATUS_FRESH_SECONDS) + ",";
   payload += "\"instance_id\":\"" + g_traderControlInstanceId + "\",";
   payload += "\"magic_number\":" + IntegerToString(MagicNumber) + ",";
   payload += "\"owner_id\":\"" + g_traderControlOwnerId + "\",";
   payload += "\"orders_enabled\":" + (OrdersEnabled ? "true" : "false") + ",";
   payload += "\"protocol_version\":" + IntegerToString(TRADER_CONTROL_PROTOCOL_VERSION) + ",";
   payload += "\"reason\":\"" + JsonEscape(g_traderControlReason) + "\",";
   payload += "\"symbol\":\"" + JsonEscape(_Symbol) + "\",";
   payload += "\"terminal_creation_time\":" +
              (string)g_traderControlTerminalCreationTime + ",";
   payload += "\"terminal_pid\":" + (string)g_traderControlTerminalPid + ",";
   payload += "\"updated_at\":" + IntegerToString((long)now) + "}";
   string why = "";
   bool published = PublishVerifiedCommonSnapshot(TraderControlStatusFile(), payload, why);
   ReportDesktopStatusPublication(published, why);
   return published;
}

bool LaunchDesktopTraderControls(string &why)
{
   if(!LaunchDesktopTraderWindow)
   { why = "Automatic launch disabled; waiting for a manually started matching Trader Controls window."; return true; }
   if(!MQLInfoInteger(MQL_DLLS_ALLOWED))
   { why = "Desktop Trader Controls require Allow DLL imports for automatic launch; commands are disabled."; return false; }
   if(g_traderControlTerminalPid == 0 || g_traderControlTerminalCreationTime <= 0)
   { why = "The owning MT5 process identity is unavailable; desktop controls were not launched."; return false; }

   string configuredPython = TrimText(PythonExecutable);
   string python = TraderControlLaunchExecutable(configuredPython);
   string script = TrimText(TraderControlWindowScriptPath);
   string common = TraderControlCommonFilesPath();
   if(configuredPython == "" || !TraderControlConfiguredFileExists(configuredPython))
   { why = "Configured PythonExecutable is missing or invalid: " + configuredPython; return false; }
   if(python == "" || !TraderControlConfiguredFileExists(python))
   { why = "Trader Controls launch executable is missing or invalid: " + python; return false; }
   if(script == "" || !TraderControlConfiguredFileExists(script))
   { why = "Configured TraderControlWindowScriptPath is missing or invalid: " + script; return false; }
   if(common == "")
   { why = "TERMINAL_COMMONDATA_PATH is unavailable; desktop commands are disabled."; return false; }

   string params = TraderControlQuoteArg(script) +
                   " --common-dir " + TraderControlQuoteArg(common) +
                   " --instance-id " + TraderControlQuoteArg(g_traderControlInstanceId) +
                   " --owner-id " + TraderControlQuoteArg(g_traderControlOwnerId) +
                   " --attachment-id " + TraderControlQuoteArg(g_traderControlAttachment) +
                   " --account-observed " + (string)g_traderControlAccountObserved +
                   " --account-login " + (string)g_traderControlAccountLogin +
                   " --account-server " + TraderControlQuoteArg(g_traderControlAccountServer) +
                   " --chart-id " + (string)ChartID() +
                   " --symbol " + TraderControlQuoteArg(_Symbol) +
                   " --magic " + IntegerToString(MagicNumber) +
                   " --ea-version " + TraderControlQuoteArg(EA_VERSION) +
                   " --terminal-pid " + (string)g_traderControlTerminalPid +
                   " --terminal-created " + (string)g_traderControlTerminalCreationTime +
                   " --refresh-ms " + IntegerToString(SafeTraderControlRefreshMs());
   ResetLastError();
   long result = ShellExecuteW(0, "open", python, params,
                               TraderControlDirectoryName(script), TRADER_CONTROL_SW_SHOWMINNOACTIVE);
   if(result <= 32)
   {
      why = "ShellExecuteW rejected the Trader Controls launch. result=" + (string)result +
            " error=" + IntegerToString(GetLastError());
      return false;
   }
   why = "Trader Controls launch accepted; waiting for fresh instance-scoped commands.";
   return true;
}

bool ReadDesktopJsonString(const string payload, const string key, string &value)
{
   string token = "\"" + key + "\":\"";
   int at = StringFind(payload, token);
   if(at < 0 || StringFind(payload, token, at + StringLen(token)) >= 0) return false;
   int start = at + StringLen(token);
   int stop = StringFind(payload, "\"", start);
   if(stop < start) return false;
   value = StringSubstr(payload, start, stop - start);
   return StringFind(value, "\\") < 0;
}

bool ReadDesktopJsonLong(const string payload, const string key, long &value)
{
   string token = "\"" + key + "\":";
   int at = StringFind(payload, token);
   if(at < 0 || StringFind(payload, token, at + StringLen(token)) >= 0) return false;
   int start = at + StringLen(token);
   int stop = start;
   while(stop < StringLen(payload))
   {
      ushort ch = StringGetCharacter(payload, stop);
      if(ch < 48 || ch > 57) break;
      stop++;
   }
   string number = StringSubstr(payload, start, stop - start);
   return ParseNonnegativeLongStrict(number, value);
}

bool IsDesktopCommandIdValid(const string commandId)
{
   if(StringLen(commandId) != 36) return false;
   for(int i = 0; i < 36; i++)
   {
      ushort ch = StringGetCharacter(commandId, i);
      if(i == 8 || i == 13 || i == 18 || i == 23)
      { if(ch != 45) return false; continue; }
      if(!((ch >= 48 && ch <= 57) || (ch >= 97 && ch <= 102))) return false;
   }
   ushort variant = StringGetCharacter(commandId, 19);
   return (StringGetCharacter(commandId, 14) == 52 &&
           (variant == 56 || variant == 57 || variant == 97 || variant == 98));
}

bool IsDesktopActionAllowed(const string action)
{
   return (action == "market" || action == "limit" ||
           action == "trendline" || action == "ema_bounce");
}

bool ReadDesktopTraderCommand(DesktopTraderCommand &command, string &why)
{
   if(!TraderControlAccountMatches()) { why = ""; return false; }
   int handle = FileOpen(TraderControlCommandFile(),
                         FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ);
   if(handle == INVALID_HANDLE){ why = ""; return false; }
   int size = (int)FileSize(handle);
   string payload = (size > 0 ? FileReadString(handle, size) : "");
   FileClose(handle);

   long protocol=0, created=0;
   string attachment = "";
   if(!ReadDesktopJsonString(payload, "attachment_id", attachment) ||
      !ReadDesktopJsonString(payload, "action", command.action) ||
      !ReadDesktopJsonString(payload, "command_id", command.commandId) ||
      !ReadDesktopJsonLong(payload, "created_at", created) ||
      !ReadDesktopJsonString(payload, "instance_id", command.instanceId) ||
      !ReadDesktopJsonLong(payload, "protocol_version", protocol))
   { why = "Malformed desktop command JSON."; return false; }
   // A reattachment must not overwrite the original result with a parser,
   // stale-attachment or replay rejection for a command already consumed.
   if(command.instanceId == g_traderControlInstanceId && IsDesktopCommandIdValid(command.commandId) &&
      FileIsExist(TraderControlConsumedFile(command.commandId),FILE_COMMON))
   { why=""; return false; }
   string canonical = "{\"action\":\"" + command.action + "\",\"attachment_id\":\"" + attachment + "\",\"command_id\":\"" +
                      command.commandId + "\",\"created_at\":" + (string)created +
                      ",\"instance_id\":\"" + command.instanceId +
                      "\",\"protocol_version\":" + (string)protocol + "}";
   if(handoffSeen)
   {
      string hash="";
      if(!ReadDesktopJsonString(payload,"plan_hash",hash) || hash!=offeredHash || StringLen(hash)!=64)
      { why="The clicked plan has changed."; return false; }
      StringReplace(canonical,",\"protocol_version\":",",\"plan_hash\":\""+hash+"\",\"protocol_version\":");
   }
   if(payload != canonical)
   { why = "Desktop command is non-canonical or contains unsupported fields."; return false; }
   command.protocolVersion = (int)protocol;
   command.createdAt = (datetime)created;
   if(command.protocolVersion != TRADER_CONTROL_PROTOCOL_VERSION)
   { why = "Desktop command protocol version mismatch."; return false; }
   if(attachment != g_traderControlAttachment)
   { why = "Desktop command does not belong to the current EA attachment."; return false; }
   if(command.instanceId != g_traderControlInstanceId)
   { why = "Desktop command instance identity mismatch."; return false; }
   if(!IsDesktopCommandIdValid(command.commandId))
   { why = "Desktop command ID is not a valid UUIDv4."; return false; }
   if(handoffSeen && (offeredReason!="" || command.commandId!=offeredId || command.action!=offeredAction))
   { why=offeredReason!=""?offeredReason:"Command does not match the current calculated plan."; return false; }
   if(!IsDesktopActionAllowed(command.action))
   { why = "Desktop command action is unknown."; return false; }
   datetime now = TimeGMT();
   if(command.createdAt > now + 5 || command.createdAt < now - TRADER_CONTROL_COMMAND_MAX_AGE_SECONDS)
   { why = "Desktop command is stale or has an invalid future timestamp."; return false; }
   if(UsePriceDistanceInputs &&
      (command.createdAt <= g_portablePresetInitializedAt || command.createdAt > now))
   { why = "Portable preset command was not created during the current EA initialization."; return false; }
   why = "";
   return true;
}

bool AcquireDesktopCommandGate(int &handle, string &why)
{
   handle = INVALID_HANDLE;
   for(int attempt = 0; attempt < 20; attempt++)
   {
      ResetLastError();
      handle = FileOpen(TraderControlGateFile(), FILE_READ | FILE_WRITE | FILE_BIN | FILE_COMMON);
      if(handle != INVALID_HANDLE){ why = ""; return true; }
      Sleep(25);
   }
   why = "Could not acquire the instance-scoped desktop command gate.";
   return false;
}

bool ConsumeDesktopTraderCommand(const DesktopTraderCommand &command,
                                 bool &alreadyConsumed, string &why)
{
   alreadyConsumed = false;
   string marker = TraderControlConsumedFile(command.commandId);
   if(FileIsExist(marker, FILE_COMMON))
   {
      alreadyConsumed = true;
      why = "Command ID was already consumed; replay rejected.";
      return false;
   }
   string payload = "{\"command_id\":\"" + command.commandId +
                    "\",\"consumed_at\":" + IntegerToString((long)TimeGMT()) +
                    ",\"instance_id\":\"" + g_traderControlInstanceId +
                    "\",\"protocol_version\":" + IntegerToString(TRADER_CONTROL_PROTOCOL_VERSION) + "}";
   return WriteVerifiedCommonText(marker, payload, why);
}

bool WriteDesktopTraderResult(const DesktopTraderResult &result)
{
   string payload = "{";
   payload += "\"action\":\"" + result.action + "\",";
   payload += "\"command_id\":\"" + result.commandId + "\",";
   payload += "\"attachment_id\":\"" + g_traderControlAttachment + "\",";
   payload += "\"instance_id\":\"" + g_traderControlInstanceId + "\",";
   payload += "\"outcome\":\"" + result.outcome + "\",";
   payload += "\"protocol_version\":" + IntegerToString(TRADER_CONTROL_PROTOCOL_VERSION) + ",";
   payload += "\"reason\":\"" + JsonEscape(result.reason) + "\",";
   payload += "\"retcode\":" + (string)result.retcode + ",";
   payload += "\"ticket\":" + (string)result.ticket + ",";
   payload += "\"updated_at\":" + IntegerToString((long)TimeGMT()) + "}";
   string why = "";
   if(PublishVerifiedCommonSnapshot(TraderControlResultFile(), payload, why)) return true;
   Print(EA_COMMENT, ": desktop result write failed: ", why);
   return false;
}


string ReadDesktopRecord(const string path, const ulong limit)
{
   int file=FileOpen(path,FILE_READ|FILE_TXT|FILE_ANSI|FILE_COMMON|FILE_SHARE_READ);
   if(file==INVALID_HANDLE) return "";
   ulong size=FileSize(file);
   string text=size>0 && size<=limit ? FileReadString(file,(int)size) : "";
   FileClose(file);
   return text;
}

bool ReadConsumedDesktopCommand(const string id, long &when)
{
   if(!IsDesktopCommandIdValid(id)) return false;
   string text=ReadDesktopRecord(TraderControlConsumedFile(id),512);
   if(!ReadDesktopJsonLong(text,"consumed_at",when) || when<=0) return false;
   return text=="{\"command_id\":\""+id+"\",\"consumed_at\":"+(string)when+
                ",\"instance_id\":\""+g_traderControlInstanceId+"\",\"protocol_version\":1}";
}

// Market closed can be transient for strategy scheduling and still be a
// conclusive rejection of a single desktop request.
bool DefiniteDesktopRejection(const uint code)
{
   return code==TRADE_RETCODE_MARKET_CLOSED || IsDefinitePendingRejectionRetcode(code);
}

bool DesktopOrderIdentity(const string symbol,const long magic,const string comment,const string expected)
{
   return symbol==_Symbol && magic==MagicNumber && comment==expected;
}

bool NoDesktopAcceptanceEvidence(const string comment,string &why)
{
   if(comment=="" || comment=="-" || !TraderControlAccountMatches() || !TerminalInfoInteger(TERMINAL_CONNECTED))
   { why="Exact broker identity or connection is unavailable."; return false; }
   int orders=OrdersTotal(), positions=PositionsTotal();
   for(int i=orders-1;i>=0;i--)
   {
      if(OrderGetTicket(i)==0) { why="Could not read a current order."; return false; }
      ResetLastError();
      string symbol=OrderGetString(ORDER_SYMBOL), notes=OrderGetString(ORDER_COMMENT);
      long magic=OrderGetInteger(ORDER_MAGIC);
      if(symbol=="" || GetLastError()!=0) { why="Could not read current order identity."; return false; }
      if(DesktopOrderIdentity(symbol,magic,notes,comment))
      { why="A matching current order contradicts the rejection."; return false; }
   }
   for(int i=positions-1;i>=0;i--)
   {
      string symbol=PositionGetSymbol(i);
      if(symbol=="") { why="Could not read a current position."; return false; }
      if(symbol!=_Symbol) continue;
      ResetLastError();
      long magic=PositionGetInteger(POSITION_MAGIC);
      string notes=PositionGetString(POSITION_COMMENT);
      if(GetLastError()!=0) { why="Could not read current position identity."; return false; }
      if(DesktopOrderIdentity(symbol,magic,notes,comment))
      { why="A matching current position contradicts the rejection."; return false; }
   }
   if(!HistorySelect(0,TimeCurrent()))
   { why="Could not inspect broker order and deal history."; return false; }
   for(int i=HistoryOrdersTotal()-1;i>=0;i--)
   {
      ulong ticket=HistoryOrderGetTicket(i);
      if(ticket==0) { why="Could not read a broker history order."; return false; }
      ResetLastError();
      string symbol=HistoryOrderGetString(ticket,ORDER_SYMBOL), notes=HistoryOrderGetString(ticket,ORDER_COMMENT);
      long magic=HistoryOrderGetInteger(ticket,ORDER_MAGIC), state=HistoryOrderGetInteger(ticket,ORDER_STATE);
      if(symbol=="" || GetLastError()!=0) { why="Could not read broker order history identity."; return false; }
      if(DesktopOrderIdentity(symbol,magic,notes,comment) && state!=ORDER_STATE_REJECTED)
      { why="Matching order history contradicts the rejection."; return false; }
   }
   for(int i=HistoryDealsTotal()-1;i>=0;i--)
   {
      ulong ticket=HistoryDealGetTicket(i);
      if(ticket==0) { why="Could not read a broker history deal."; return false; }
      ResetLastError();
      string symbol=HistoryDealGetString(ticket,DEAL_SYMBOL), notes=HistoryDealGetString(ticket,DEAL_COMMENT);
      long magic=HistoryDealGetInteger(ticket,DEAL_MAGIC);
      if(GetLastError()!=0) { why="Could not read broker deal history identity."; return false; }
      if(DesktopOrderIdentity(symbol,magic,notes,comment))
      { why="Matching deal history contradicts the rejection."; return false; }
   }
   if(orders!=OrdersTotal() || positions!=PositionsTotal() || !TraderControlAccountMatches())
   { why="Broker account or active orders changed during reconciliation."; return false; }
   why="";
   return true;
}

string DesktopReconciliationBlock()
{
   string id=ReadDesktopRecord(TraderControlInFlightFile(),64), command=ReadDesktopRecord(TraderControlCommandFile(),1024);
   string previous=ReadDesktopRecord(TraderControlResultFile(),2048), action="", found="", outcome="";
   long code=0,ticket=0;
   if(!IsDesktopCommandIdValid(id))
      return "Execution blocked: unreadable Trader reservation. Keep the marker and inspect FILE_COMMON and the MT5 Experts log.";
   string detail="Trader action "+id;
   if(ReadDesktopJsonString(command,"command_id",found) && found==id &&
      ReadDesktopJsonString(command,"action",action) && IsDesktopActionAllowed(action)) detail=action+" "+id;
   if(ReadDesktopJsonString(previous,"command_id",found) && found==id &&
      ReadDesktopJsonString(previous,"outcome",outcome) && outcome=="uncertain" &&
      ReadDesktopJsonLong(previous,"retcode",code) && ReadDesktopJsonLong(previous,"ticket",ticket))
      detail+=" (retcode "+(string)code+", ticket "+(string)ticket+")";
   return "Execution blocked: "+detail+" needs its broker outcome reconciled. "+desktopReconciliationWhy+
          " Check MT5 orders, positions and account history before another click.";
}

bool PublishDesktopOutcome(const DesktopTraderResult &result)
{
   const string stamp="TraderDesktopOutcome1|"+g_traderControlOwnerId+"|"+result.commandId+"|"+
                      result.action+"|"+result.outcome+"|"+(string)result.retcode+"|"+
                      (string)result.ticket+"|"+(result.orderComment=="" ? "-" : result.orderComment);
   string why;
   if(FileIsExist(DesktopOutcomeFile(result.commandId),FILE_COMMON))
      return VerifyCommonText(DesktopOutcomeFile(result.commandId),stamp,why);
   if(PublishVerifiedCommonSnapshot(DesktopOutcomeFile(result.commandId),stamp,why)) return true;
   Print(EA_COMMENT,": could not durably record desktop outcome ",result.commandId,": ",why);
   return false;
}

bool ReconcileLegacyDesktopRejection(const string id,const long consumedAt,string &why);
bool ConsumeRejectedTrendline(const string id,const string comment,string &why);

// Called under the command gate. The replaceable result.json and absence
// of a live order by themselves cannot prove the outcome of a submission.
void ReconcileDesktopAction()
{
   if(!TraderControlAccountMatches() || !FileIsExist(TraderControlInFlightFile(),FILE_COMMON)) return;
   desktopReconciliationWhy="";
   string id=ReadDesktopRecord(TraderControlInFlightFile(),64), why="";
   long consumedAt=0;
   if(!ReadConsumedDesktopCommand(id,consumedAt)) return;
   string row=ReadDesktopRecord(DesktopOutcomeFile(id),512), fields[];
   if(row=="")
   {
      if(FileIsExist(DesktopOutcomeFile(id),FILE_COMMON) ||
         !ReconcileLegacyDesktopRejection(id,consumedAt,why))
      { desktopReconciliationWhy=why; return; }
      row=ReadDesktopRecord(DesktopOutcomeFile(id),512);
   }
   long retcode=0,ticket=0;
   if(StringSplit(row,'|',fields)!=8 || fields[0]!="TraderDesktopOutcome1" ||
      fields[1]!=g_traderControlOwnerId || fields[2]!=id || !IsDesktopActionAllowed(fields[3]) ||
      !ParseNonnegativeLongStrict(fields[5],retcode) || retcode>65535 ||
      !ParseNonnegativeLongStrict(fields[6],ticket)) return;
   string outcome=fields[4];
   if(outcome=="rejected")
   {
      if(ticket!=0 || !DefiniteDesktopRejection((uint)retcode) ||
         !NoDesktopAcceptanceEvidence(fields[7],why))
      { desktopReconciliationWhy=why; return; }
      if(fields[3]=="trendline" && !ConsumeRejectedTrendline(id,fields[7],why))
      { desktopReconciliationWhy=why; return; }
   }
   else if(outcome=="accepted")
   { if(!IsTradePlacementAccepted((uint)retcode) || ticket==0) return; }
   else if(outcome!="blocked" || retcode!=0) return;
   if(!VerifyCommonText(TraderControlInFlightFile(),id,why) ||
      (!FileDelete(TraderControlInFlightFile(),FILE_COMMON) && FileIsExist(TraderControlInFlightFile(),FILE_COMMON)))
   { desktopReconciliationWhy="The verified disposition is saved, but the reservation file could not be released."; return; }
   if(outcome=="rejected")
      desktopReconciliationNote=fields[3]+" rejected"+(retcode==TRADE_RETCODE_MARKET_CLOSED ? " (market closed, 10018)." :
                               " (retcode "+(string)retcode+").")+" The old action will not retry. Calculate a fresh plan.";
   Print(EA_COMMENT,": reconciled desktop ",fields[3]," ",id," as ",outcome," retcode=",retcode," ticket=",ticket);
}

void SetDesktopResult(DesktopTraderResult &result, const string outcome,
                      const string reason, const uint retcode=0, const ulong ticket=0)
{
   result.outcome = outcome;
   result.reason = reason;
   result.retcode = retcode;
   result.ticket = ticket;
}

bool DesktopOneTradeBlock(string &why, ulong &ticket)
{
   ticket = 0;
   if(!EnforceOneTradeAtATime) return false;
   if(PositionSelect(_Symbol))
   { ticket = (ulong)PositionGetInteger(POSITION_TICKET); why = "An open position already exists for this symbol."; return true; }
   if(HasBlockingPendingOrderForMarket(ticket))
   { why = "A same-symbol/same-magic pending order already exists."; return true; }
   return false;
}

bool ObservableDesktopMarketTicket(const ulong order,const ulong deal,const string comment)
{
   if(order>0 && OrderSelect(order))
      return DesktopOrderIdentity(OrderGetString(ORDER_SYMBOL),OrderGetInteger(ORDER_MAGIC),
                                  OrderGetString(ORDER_COMMENT),comment);
   if(deal>0 && HistoryDealSelect(deal) &&
      DesktopOrderIdentity(HistoryDealGetString(deal,DEAL_SYMBOL),HistoryDealGetInteger(deal,DEAL_MAGIC),
                           HistoryDealGetString(deal,DEAL_COMMENT),comment)) return true;
   if(order>0 && HistoryOrderSelect(order) && HistoryOrderGetInteger(order,ORDER_STATE)!=ORDER_STATE_REJECTED)
      return DesktopOrderIdentity(HistoryOrderGetString(order,ORDER_SYMBOL),HistoryOrderGetInteger(order,ORDER_MAGIC),
                                  HistoryOrderGetString(order,ORDER_COMMENT),comment);
   return false;
}

void ExecuteDesktopMarket(const string commandId, DesktopTraderResult &result)
{
   bool isBuy = (StandardMarketSide == STD_MARKET_BUY);
   string why = "";
   ulong blocking = 0;
   if(DesktopOneTradeBlock(why, blocking))
   { SetDesktopResult(result, "blocked", why, 0, blocking); return; }
   if(!ValidateTradingReadiness(isBuy, why))
   { SetDesktopResult(result, "blocked", why); return; }
   MqlTick liveTick;
   if(!SymbolInfoTick(_Symbol, liveTick) || liveTick.bid <= 0.0 || liveTick.ask <= 0.0)
   { SetDesktopResult(result, "blocked", "Fresh live Bid/Ask is unavailable."); return; }
   double entry = NormalizePrice(isBuy ? liveTick.ask : liveTick.bid);
   double sl=0.0, tp=0.0, volume=0.0, riskRounded=0.0, riskBuffered=0.0;
   int chosenRiskBuffer=0;
   if(!BuildSLFromDistance(entry, isBuy, sl, why) ||
      !ComputeVolumeFromRisk(entry, sl, volume, riskRounded, riskBuffered, chosenRiskBuffer, why) ||
      !ValidateVolumeForBroker(volume, why))
   { SetDesktopResult(result, "blocked", why); return; }
   int autoTpPts=0; double effectiveNetRR=0.0;
   if(AutoTP_NetRR_Enabled)
   {
      if(!ComputeAutoTP_NetRR(entry, isBuy, volume, riskRounded, riskBuffered,
                             tp, autoTpPts, effectiveNetRR, why, true))
      { SetDesktopResult(result, "blocked", why); return; }
   }
   else if(!BuildTPManualFromDistance(entry, isBuy, tp, why))
   { SetDesktopResult(result, "blocked", why); return; }
   if(!ValidateMarketStopsAtLiveQuote(isBuy, liveTick.bid, liveTick.ask, sl, tp, why))
   { SetDesktopResult(result, "blocked", why); return; }

   string automaticBufferNote = AutoFitRiskSlippageBuffer
      ? "Automatic risk buffer selected " + IntegerToString(chosenRiskBuffer) + " MT5 points. "
      : "";
   string comment = "TDM:" + ShortStableFingerprint(commandId);
   result.orderComment=comment;
   bool sendOk = isBuy
      ? trade.Buy(volume, _Symbol, 0.0, sl, tp, comment)
      : trade.Sell(volume, _Symbol, 0.0, sl, tp, comment);
   uint retcode = trade.ResultRetcode();
   ulong order = (ulong)trade.ResultOrder();
   ulong deal = (ulong)trade.ResultDeal();
   ulong ticket = order > 0 ? order : deal;
   if(sendOk && IsTradePlacementAccepted(retcode) && ticket > 0 && ObservableDesktopMarketTicket(order,deal,comment))
   { SetDesktopResult(result, "accepted", automaticBufferNote + "Broker accepted the one-shot desktop market request.", retcode, ticket); return; }
   if(DefiniteDesktopRejection(retcode) && ticket == 0)
      SetDesktopResult(result, "rejected", automaticBufferNote + trade.ResultRetcodeDescription()+
                       ". No order placed. Calculate a fresh plan.", retcode, 0);
   else
      SetDesktopResult(result, "uncertain", automaticBufferNote + "Market request has no confirmed matching broker record; no retry will occur. " + trade.ResultRetcodeDescription(), retcode, ticket);
}

void ExecuteDesktopPendingAtEntry(const bool isBuyLimit, const double entry,
                                  const string comment, DesktopTraderResult &result)
{
   string why = "";
   ulong blocking = 0;
   if(DesktopOneTradeBlock(why, blocking))
   { SetDesktopResult(result, "blocked", why, 0, blocking); return; }
   ResetTrendlinePlacementMetadata();
   result.orderComment=comment;
   bool placed = PlaceOrReplacePendingLimitAtEntry(isBuyLimit, entry, false, comment, why);
   uint retcode = g_lastPendingBrokerAttempted ? trade.ResultRetcode() : 0;
   ulong ticket = g_lastPendingBrokerAttempted ? (ulong)trade.ResultOrder() : 0;
   if(ticket==0 && g_lastPendingBrokerAttempted) ticket=trade.ResultDeal();
   if(placed && g_ticket > 0)
   { SetDesktopResult(result, "accepted", "Broker accepted and exposed the one-shot pending order.", retcode, g_ticket); return; }
   if(!g_lastPendingBrokerAttempted)
   { SetDesktopResult(result, "blocked", why); return; }
   if(g_lastPendingAcceptanceMismatch || ticket > 0 || !DefiniteDesktopRejection(retcode))
   { SetDesktopResult(result, "uncertain", why + " No retry will occur.", retcode, ticket); return; }
   SetDesktopResult(result, "rejected", trade.ResultRetcodeDescription()+
                    " ("+(string)retcode+"). No order placed. Calculate a fresh plan.", retcode, 0);
}

void ExecuteDesktopLimit(DesktopTraderResult &result)
{
   bool isBuyLimit = (StandardLimitSide == STD_BUY_LIMIT);
   ExecuteDesktopPendingAtEntry(isBuyLimit, StandardLimitEntryPrice,
                                "TDL:" + ShortStableFingerprint(result.commandId), result);
}

// Only the click that received this broker ticket may start following it.
struct DesktopEmaOrder
{
   ulong ticket;
   bool buy;
   string comment;
   double volume;
   datetime expiration;
   datetime bar;
   double entry;
   double sl;
   double tp;
   bool paused;
   string owner;
   int timeframe;
};
DesktopEmaOrder emaOrder;

// One handoff slot per chart in this terminal process. Only REASON_ACCOUNT
// writes it. The very next initialization consumes it, even on another account.
string EmaHandoffFile()
{
   return "TraderEMA."+(string)g_traderControlTerminalCreationTime+"."+
          (string)g_traderControlTerminalPid+"."+(string)ChartID()+".handoff";
}

void SaveEmaReconnectHandoff()
{
   if(emaOrder.ticket==0 || g_traderControlTerminalPid==0 || g_traderControlTerminalCreationTime<=0) return;
   string terms=emaOrder.owner+"|"+_Symbol+"|"+(string)emaOrder.timeframe+"|"+(string)emaOrder.ticket+"|"+
                emaOrder.comment+"|"+(emaOrder.buy?"1":"0")+"|"+DoubleToString(emaOrder.volume,8)+"|"+
                IntegerToString((long)emaOrder.expiration)+"|"+IntegerToString((long)emaOrder.bar)+"|"+
                DoubleToString(emaOrder.entry,_Digits)+"|"+DoubleToString(emaOrder.sl,_Digits)+"|"+
                DoubleToString(emaOrder.tp,_Digits)+"|"+(emaOrder.paused?"1":"0")+"|"+
                IntegerToString((long)GlobalVariableGet("TCA."+emaOrder.owner)+1);
   if(activePlanId!="") terms+="|"+activePlanId+"|"+activePlanHash;
   string why="";
   if(!PublishVerifiedCommonSnapshot(EmaHandoffFile(),terms+"|"+ShortStableFingerprint(terms),why))
      Print(EA_COMMENT,": EMA reconnect handoff failed: ",why);
}

bool RestoreEmaReconnectHandoff(const long generation)
{
   ZeroMemory(emaOrder);
   if(g_traderControlTerminalPid==0 || g_traderControlTerminalCreationTime<=0) return false;
   string path=EmaHandoffFile();
   if(!FileIsExist(path,FILE_COMMON)) return false;
   int handle=FileOpen(path,FILE_READ|FILE_COMMON|FILE_ANSI|FILE_TXT);
   if(handle==INVALID_HANDLE) return false;
   string line=FileSize(handle)<=512 ? FileReadString(handle) : "";
   bool complete=FileIsEnding(handle);
   FileClose(handle);
   if(!FileDelete(path,FILE_COMMON) || !complete) return false;
   string fields[];
   int count=StringSplit(line,'|',fields);
   if((count!=15 && count!=17) || fields[0]!=g_traderControlOwnerId ||
      fields[1]!=_Symbol || fields[2]!=IntegerToString((int)_Period) ||
      fields[13]!=IntegerToString(generation) || StringLen(fields[count-1])!=16 ||
      ShortStableFingerprint(StringSubstr(line,0,StringLen(line)-17))!=fields[count-1]) return false;
   long ticket=0,expiration=0,bar=0;
   if(!ParseNonnegativeLongStrict(fields[3],ticket) || ticket==0 ||
      !ParseNonnegativeLongStrict(fields[7],expiration) || !ParseNonnegativeLongStrict(fields[8],bar) ||
      StringLen(fields[4])!=20 || StringFind(fields[4],"TDE:")!=0) return false;
   emaOrder.ticket=(ulong)ticket; emaOrder.owner=fields[0]; emaOrder.timeframe=(int)_Period;
   emaOrder.comment=fields[4]; emaOrder.buy=fields[5]=="1"; emaOrder.volume=StringToDouble(fields[6]);
   emaOrder.expiration=(datetime)expiration; emaOrder.bar=(datetime)bar;
   emaOrder.entry=StringToDouble(fields[9]); emaOrder.sl=StringToDouble(fields[10]);
   emaOrder.tp=StringToDouble(fields[11]); emaOrder.paused=fields[12]=="1";
   if(count==17 && !RestoreTrackedPlan(fields[14],fields[15],"ema_bounce")) emaOrder.paused=true;
   return true;
}

bool EmaEntryPrice(const double reference, const bool buy, double &entry, string &why)
{
   double grid = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double offset = EmaEntryOffsetPoints * _Point, units=0;
   if(!MathIsValidNumber(reference) || reference <= 0 || !MathIsValidNumber(offset) ||
      reference == EMPTY_VALUE || offset < 0 || grid <= 0 ||
      (offset > 0 && (!DistanceUnitsAreWhole(offset,grid,units) || !DistanceUnitsAreWhole(offset,_Point,units))))
   { why = "EMA offset must be nonnegative and fit the symbol trade tick."; return false; }
   entry = NormalizePrice(MathRound((reference + (buy ? offset : -offset))/grid)*grid);
   return entry > 0 && PriceLevelIsOnTradeGrid(entry, why);
}

bool ExactDesktopEmaOrder()
{
   return OrderSelect(emaOrder.ticket) && OrderGetString(ORDER_SYMBOL) == _Symbol &&
          OrderGetInteger(ORDER_MAGIC) == MagicNumber && OrderGetString(ORDER_COMMENT) == emaOrder.comment &&
          OrderGetInteger(ORDER_TYPE) == (emaOrder.buy ? ORDER_TYPE_BUY_LIMIT : ORDER_TYPE_SELL_LIMIT) &&
          OrderGetInteger(ORDER_STATE) == ORDER_STATE_PLACED &&
          OrderGetDouble(ORDER_VOLUME_CURRENT) == emaOrder.volume &&
          (datetime)OrderGetInteger(ORDER_TIME_EXPIRATION) == emaOrder.expiration;
}

bool DesktopEmaTermsMatch(const double entry, const double sl, const double tp)
{
   return !PricesMateriallyDiffer(OrderGetDouble(ORDER_PRICE_OPEN),entry) &&
          !PricesMateriallyDiffer(OrderGetDouble(ORDER_SL),sl) &&
          !PricesMateriallyDiffer(OrderGetDouble(ORDER_TP),tp);
}

void MaintainDesktopEmaOrder()
{
   if(emaOrder.ticket == 0 || !OrdersEnabled || !TraderControlAccountMatches() ||
      !TerminalInfoInteger(TERMINAL_CONNECTED)) return;
   if(!ExactDesktopEmaOrder())
   {
      // A temporarily missing ticket on reconnect is never replaced or adopted.
      if(!OrderSelect(emaOrder.ticket) && HistoryOrderSelect(emaOrder.ticket))
      { emaOrder.ticket = 0; g_traderControlReason = "EMA tracking ended: ticket filled, changed or closed."; }
      return;
   }
   if(emaOrder.paused) return;
   if(!DesktopEmaTermsMatch(emaOrder.entry,emaOrder.sl,emaOrder.tp))
   { emaOrder.paused=true; g_traderControlReason="EMA tracking paused: pending prices were changed externally."; return; }
   datetime bar = iTime(_Symbol, _Period, 0);
   if(bar <= emaOrder.bar) return;
   double fast=0, slow=0, trend=0;
   if(UseDualEMA)
   { if(!GetBufferValue(hFast,0,0,fast) || !GetBufferValue(hSlow,0,0,slow)) return; }
   else if(!GetBufferValue(hTrend,0,0,trend)) return;
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol,tick) || tick.bid <= 0 || tick.ask < tick.bid) return;
   double reference = SelectEmaBounceReference(fast,slow,trend);
   if(reference <= 0 || reference == EMPTY_VALUE || !MathIsValidNumber(reference)) return;
   emaOrder.bar = bar;
   bool buy = emaOrder.buy;
   double oldEntry = OrderGetDouble(ORDER_PRICE_OPEN), entry=0, sl=0, tp=0;
   double volume=0, nominal=0, buffered=0, rr=0;
   int cushion=0, points=0;
   string why="";
   long freeze=0;
   if(!SymbolInfoInteger(_Symbol,SYMBOL_TRADE_FREEZE_LEVEL,freeze) || freeze < 0)
      why = "Broker freeze level unavailable.";
   else if(freeze > 0 && (buy ? tick.ask-oldEntry : oldEntry-tick.bid) <= freeze*_Point + _Point*1e-8)
      why = "Existing EMA pending entry is within the broker freeze level.";
   else if(EmaEntryPrice(reference,buy,entry,why) && ValidateTradingReadiness(buy,why) &&
           IsLimitPriceValid(entry,buy,why) && BuildSLFromDistance(entry,buy,sl,why) &&
           ComputeVolumeFromRisk(entry,sl,volume,nominal,buffered,cushion,why,emaOrder.volume) && ValidateVolumeForBroker(volume,why))
   {
      if(volume != emaOrder.volume) why = "Risk sizing requires a different volume; existing ticket retained.";
      else if(AutoTP_NetRR_Enabled ? ComputeAutoTP_NetRR(entry,buy,volume,nominal,buffered,tp,points,rr,why,false,true)
                                  : BuildTPManualFromDistance(entry,buy,tp,why))
      {
         if(!ExactDesktopEmaOrder() || !DesktopEmaTermsMatch(emaOrder.entry,emaOrder.sl,emaOrder.tp))
         { emaOrder.paused=true; g_traderControlReason="EMA tracking paused: ticket changed during preparation."; return; }
         if(DesktopEmaTermsMatch(entry,sl,tp)) return;
         ENUM_ORDER_TYPE_TIME lifetime = (ENUM_ORDER_TYPE_TIME)OrderGetInteger(ORDER_TYPE_TIME);
         bool sent = trade.OrderModify(emaOrder.ticket,entry,sl,tp,lifetime,emaOrder.expiration,0);
         uint code = trade.ResultRetcode();
         bool exact = ExactDesktopEmaOrder();
         if(sent && (code == TRADE_RETCODE_DONE || code == TRADE_RETCODE_NO_CHANGES) && exact && DesktopEmaTermsMatch(entry,sl,tp))
         { emaOrder.entry=entry; emaOrder.sl=sl; emaOrder.tp=tp; g_traderControlReason = "EMA pending ticket updated at the new bar."; return; }
         why = "EMA ticket modification unconfirmed, broker retcode " + IntegerToString(code);
         if(!exact || !IsDefinitePendingRejectionRetcode(code)) emaOrder.paused = true;
      }
   }
   g_traderControlReason = "EMA move blocked: " + why;
   Print(EA_COMMENT, ": ", g_traderControlReason);
}

void ExecuteDesktopEmaBounce(DesktopTraderResult &result)
{
   double fast0=0.0, slow0=0.0, trend0=0.0;
   double reference=0.0;
   bool isBuyLimit=false;
   if(UseDualEMA)
   {
      if(!GetBufferValue(hFast, 0, 0, fast0) || !GetBufferValue(hSlow, 0, 0, slow0))
      { SetDesktopResult(result, "blocked", "Current Fast/Slow EMA values are unavailable."); return; }
      if(!PricesMateriallyDiffer(fast0, slow0))
      { SetDesktopResult(result, "blocked", "Fast and Slow EMA values are equal; direction is ambiguous."); return; }
      isBuyLimit = (fast0 > slow0);
      reference = SelectEmaBounceReference(fast0, slow0, 0.0);
   }
   else
   {
      double trend1=0.0;
      double close1=iClose(_Symbol, _Period, 1);
      if(close1 <= 0.0 || !GetBufferValue(hTrend, 0, 0, trend0) ||
         !GetBufferValue(hTrend, 0, 1, trend1))
      { SetDesktopResult(result, "blocked", "Trend EMA or latest completed candle is unavailable."); return; }
      if(!PricesMateriallyDiffer(close1, trend1))
      { SetDesktopResult(result, "blocked", "Latest completed close equals the Trend EMA; direction is ambiguous."); return; }
      isBuyLimit = (close1 > trend1);
      reference = SelectEmaBounceReference(0.0, 0.0, trend0);
   }
   double entry=0;
   string why="";
   if(!EmaEntryPrice(reference,isBuyLimit,entry,why))
   { SetDesktopResult(result,"blocked",why); return; }
   if(emaOrder.ticket > 0 && (OrderSelect(emaOrder.ticket) || !HistoryOrderSelect(emaOrder.ticket)))
   { SetDesktopResult(result,"blocked","The previous EMA activation still owns a pending or unresolved ticket."); return; }
   string comment = "TDE:" + ShortStableFingerprint(result.commandId);
   ExecuteDesktopPendingAtEntry(isBuyLimit,entry,comment,result);
   if(result.outcome != "accepted") return;
   emaOrder.ticket = result.ticket;
   emaOrder.owner = g_traderControlOwnerId;
   emaOrder.timeframe = (int)_Period;
   emaOrder.buy = isBuyLimit;
   emaOrder.comment = comment;
   emaOrder.volume = OrderSelect(result.ticket) ? OrderGetDouble(ORDER_VOLUME_INITIAL) : 0;
   emaOrder.expiration = (datetime)OrderGetInteger(ORDER_TIME_EXPIRATION);
   emaOrder.entry = OrderGetDouble(ORDER_PRICE_OPEN);
   emaOrder.sl = OrderGetDouble(ORDER_SL);
   emaOrder.tp = OrderGetDouble(ORDER_TP);
   emaOrder.paused = false;
   emaOrder.bar = iTime(_Symbol,_Period,0);
   if(!ExactDesktopEmaOrder())
   { emaOrder.paused=true; SetDesktopResult(result,"uncertain","Accepted EMA ticket is no longer exactly observable.",result.retcode,result.ticket); }

}

bool IsValidDesktopTrendline(const string name)
{
   if(!TrendlineExists(name)) return false;
   datetime barTime = iTime(_Symbol, _Period, 0);
   return (barTime > 0 && GetTrendlinePriceAtTime(name, barTime) > 0.0);
}

bool ResolveDesktopTrendline(string &name, string &why)
{
   if(UsePriceDistanceInputs && RequireNamedTrendline)
   {
      if(TrendlineObjectName == "")
      { why = "This preset requires the exact MT5 trendline object name."; return false; }
      int count = ObjectsTotal(0, -1, -1);
      for(int i = 0; i < count; i++)
      {
         string candidate = ObjectName(0, i, -1, -1);
         if(candidate != TrendlineObjectName) continue;
         if(!TrendlineExists(candidate))
         { why = "Named object is not an MT5 trendline: " + candidate; return false; }
         if(!IsValidDesktopTrendline(candidate))
         { why = "Named trendline has no usable price at the current chart bar: " + candidate; return false; }
         name = candidate;
         why = "";
         return true;
      }
      why = "Named trendline is missing or was renamed: " + TrendlineObjectName;
      return false;
   }

   int total = ObjectsTotal(0, -1, OBJ_TREND);
   int selectedCount = 0;
   string selected = "";
   for(int i = 0; i < total; i++)
   {
      string candidate = ObjectName(0, i, -1, OBJ_TREND);
      if(!IsValidDesktopTrendline(candidate)) continue;
      if((bool)ObjectGetInteger(0, candidate, OBJPROP_SELECTED))
      { selected = candidate; selectedCount++; }
   }
   if(selectedCount == 1){ name = selected; why = ""; return true; }
   if(selectedCount > 1)
   { why = "Multiple valid trendlines are selected; select exactly one."; return false; }
   if(IsValidDesktopTrendline(TrendlineObjectName))
   { name = TrendlineObjectName; why = ""; return true; }

   int validCount = 0;
   string only = "";
   for(int i = 0; i < total; i++)
   {
      string candidate = ObjectName(0, i, -1, OBJ_TREND);
      if(!IsValidDesktopTrendline(candidate)) continue;
      only = candidate;
      validCount++;
   }
   if(validCount == 1){ name = only; why = ""; return true; }
   why = validCount == 0 ? "No valid trendline exists on this chart."
                         : "Multiple valid trendlines exist; select exactly one.";
   return false;
}

bool SaveDesktopActiveTrendline(const string name, string &why)
{
   if(name == "" || StringFind(name, "\r") >= 0 || StringFind(name, "\n") >= 0)
   { why = "Resolved trendline name cannot be persisted safely."; return false; }
   string saved=name;
   if(activePlanId!="" && RequireNamedTrendline)
      saved="LTTPLAN "+activePlanId+" "+activePlanHash;
   return WriteVerifiedCommonText(TraderControlActiveTrendlineFile(), saved, why);
}

void LoadDesktopActiveTrendline()
{
   g_trendName = "";
   int handle = FileOpen(TraderControlActiveTrendlineFile(),
                         FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ);
   if(handle != INVALID_HANDLE)
   {
      int size = (int)FileSize(handle);
      g_trendName = size > 0 ? FileReadString(handle, size) : "";
      FileClose(handle);
   }
   string fields[];
   if(StringSplit(g_trendName,' ',fields)==3 && fields[0]=="LTTPLAN" &&
      IsDesktopCommandIdValid(fields[1]) && StringLen(fields[2])==64)
   {
      g_trendName="";
      if(activePlanId!="") return;
      DesktopPlanSettings saved=activeSettings;
      if(!RestoreTrackedPlan(fields[1],fields[2],"trendline")) return;
      g_trendName=TrendlineObjectName;
      TrendlineLifecycleRecord record; string why="";
      if(LoadTrendlineLifecycleRecord(record,why) && record.exists && record.working && record.ticket>0)
      {
         g_portablePresetActionActivated=true;
         return;
      }
      activeSettings=saved; activePlanId=""; activePlanHash=""; g_trendName="";
      trade.SetDeviationInPoints(SlippagePoints);
      return;
   }
   if(UsePriceDistanceInputs) g_trendName="";
   else if(g_trendName == "" && TrendlineObjectName != "") g_trendName = TrendlineObjectName;
}

void MaintainDesktopTrendlineLifecycle(const string source)
{
   if(FileIsExist(TraderControlInFlightFile(),FILE_COMMON)) return;
   if(UsePriceDistanceInputs && !g_portablePresetActionActivated) return;
   if(g_trendName == "") return;
   if(!OrdersEnabled || !TrendlineExists(g_trendName))
   { CancelExactTrendlineLifecyclePending(source + " inactive"); return; }
   MaintainTrendlineLifecycle(source, false);
}

void ExecuteDesktopTrendline(DesktopTraderResult &result)
{
   string line = "";
   string why = "";
   if(!ResolveDesktopTrendline(line, why))
   { SetDesktopResult(result, "blocked", why); return; }
   if(!SaveDesktopActiveTrendline(line, why))
   { SetDesktopResult(result, "blocked", why); return; }
   g_trendName = line;

   TrendlineLifecycleRecord record;
   if(!LoadTrendlineLifecycleRecord(record, why))
   { SetDesktopResult(result, "blocked", why); return; }
   if(record.exists && record.working)
   {
      if(!TerminalInfoInteger(TERMINAL_CONNECTED) || !TraderControlAccountMatches())
      { SetDesktopResult(result, "blocked", "Cannot reconcile a trendline reservation while disconnected or on another account."); return; }
      if(record.legacyPreflight)
      {
         ulong pending=0;
         if(CountTrendlinePendingIdentity(record,pending)!=0 || PositionSelect(_Symbol))
         { SetDesktopResult(result,"blocked","Legacy reservation overlaps an active order or position.",0,pending); return; }
         if(!CanConsumeLegacyPreflight(record,why))
         { SetDesktopResult(result,"blocked",why); return; }
         TrendlineLifecycleRecord consumed=record;
         consumed.working=false;
         if(!PersistTrendlineLifecycleRecord(record,consumed,why))
         { SetDesktopResult(result,"blocked",why); return; }
      }
      else MaintainTrendlineLifecycle("desktop command preflight", false);
      if(!LoadTrendlineLifecycleRecord(record, why))
      { SetDesktopResult(result, "blocked", why); return; }
      if(record.working)
      {
         if(record.ticket > 0 || CanConsumeLegacyPreflight(record,why)) why="Exact trendline lifecycle is active or unresolved.";
         SetDesktopResult(result,"blocked",why,0,record.ticket); return;
      }
   }

   ulong unrelated = 0;
   if(FindAnyPendingLimitForEA(unrelated))
   { SetDesktopResult(result, "blocked", "Another same-symbol/same-magic pending order exists.", 0, unrelated); return; }
   if(EnforceOneTradeAtATime && PositionSelect(_Symbol))
   { SetDesktopResult(result, "blocked", "An open position already exists for this symbol.", 0, (ulong)PositionGetInteger(POSITION_TICKET)); return; }

   long generation = record.exists ? TrendlineHighestHandled(record) + 1 : 1;
   if(generation <= 0 || generation > TRENDLINE_ARM_GENERATION_MAX)
   { SetDesktopResult(result, "blocked", "No higher safe trendline lifecycle generation is available."); return; }
   TrendlineLifecycleRecord armed = record;
   armed.exists = true;
   armed.generation = generation;
   armed.blockedGeneration = generation;
   armed.working = true;
   armed.replacing = false;
   armed.ticket = 0;
   armed.expiration = 0;
   armed.orderType = (Direction == TL_BUY_LIMIT ? ORDER_TYPE_BUY_LIMIT : ORDER_TYPE_SELL_LIMIT);
   armed.orderComment = TrendlineOrderComment(generation);
   result.orderComment=armed.orderComment;
   if(!PersistTrendlineLifecycleRecord(record, armed, why))
   { SetDesktopResult(result, "uncertain", "Could not verify the trendline reservation; no request was sent. "+why); return; }

   ResetTrendlinePlacementMetadata();
   bool placed = PlacePendingTrendlineGeneration(generation);
   uint retcode = g_lastPendingBrokerAttempted ? trade.ResultRetcode() : 0;
   ulong resultTicket = g_lastPendingBrokerAttempted ? (ulong)trade.ResultOrder() : 0;
   if(resultTicket==0 && g_lastPendingBrokerAttempted) resultTicket=trade.ResultDeal();
   if(placed && g_ticket > 0)
   {
      TrendlineLifecycleRecord working = armed;
      working.ticket = g_ticket;
      if(OrderSelect(g_ticket)) working.expiration = (datetime)OrderGetInteger(ORDER_TIME_EXPIRATION);
      if(!PersistTrendlineLifecycleRecord(armed, working, why))
      { SetDesktopResult(result, "uncertain", "Order is observable but durable ticket persistence failed: " + why, retcode, g_ticket); return; }
      SetDesktopResult(result, "accepted", "The trendline generation was accepted once.", retcode, g_ticket);
      return;
   }
   if(g_lastPendingAcceptanceMismatch || resultTicket > 0 ||
      (g_lastPendingBrokerAttempted && !DefiniteDesktopRejection(retcode)))
   { SetDesktopResult(result, "uncertain", "Trendline request outcome is ambiguous; lifecycle remains reserved and no retry will occur. "+why, retcode, resultTicket); return; }
   if(g_lastPendingBrokerAttempted)
   {
      // Save the server's negative reply before changing the lifecycle.
      // Reconciliation consumes this exact generation, including after reattachment.
      SetDesktopResult(result, "rejected", trade.ResultRetcodeDescription()+
                       " ("+(string)retcode+"). No order placed. Calculate a fresh plan.", retcode, 0);
      return;
   }

   TrendlineLifecycleRecord consumed = armed;
   consumed.working = false;
   if(!PersistTrendlineLifecycleRecord(armed, consumed, why))
   { SetDesktopResult(result, "uncertain", "Placement failed and consumed-state persistence also failed: " + why, retcode, 0); return; }
   SetDesktopResult(result, "blocked", "Trendline placement preflight failed; this generation is consumed.");
}

string PlanAccountMode()
{
   long mode=AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(mode==ACCOUNT_TRADE_MODE_DEMO) return "demo";
   if(mode==ACCOUNT_TRADE_MODE_REAL) return "live";
   return "";
}

bool PlanNumber(const string text)
{
   bool digit=false, dot=false;
   for(int i=0;i<StringLen(text);i++)
   {
      ushort c=StringGetCharacter(text,i);
      if(c>=48 && c<=57) digit=true;
      else if(c==46 && !dot) dot=true;
      else return false;
   }
   return digit && MathIsValidNumber(StringToDouble(text));
}

bool NextSetting(string &lines[],int &i,const string key,string &value)
{
   if(i>=ArraySize(lines) || StringFind(lines[i],key+"=")!=0) return false;
   value=StringSubstr(lines[i++],StringLen(key)+1);
   return true;
}

bool DecodePlanSettings(string &lines[],int i,DesktopPlanSettings &s,const string offeredActionForDecode)
{
   LoadManualInputs(s);
   string v="";
   long number=0;
   string strategyCode=offeredActionForDecode=="trendline"?"0":offeredActionForDecode=="ema_bounce"?"1":offeredActionForDecode=="limit"?"2":"3";
   if(!NextSetting(lines,i,"Strategy",v) || v!=strategyCode) return false;
   s.vStrategy=(StrategyMode)StringToInteger(v);
   if(!NextSetting(lines,i,"OrdersEnabled",v) || v!="true") return false;
   if(!NextSetting(lines,i,"UseDesktopTraderControls",v) || v!="true") return false;
   if(!NextSetting(lines,i,"TrendlineObjectName",v) || (offeredActionForDecode=="trendline" && v=="")) return false;
   s.vTrendlineObjectName=v;
   if(!NextSetting(lines,i,"TrendlineArmGeneration",v) || v!="0") return false;
   s.vTrendlineArmGeneration=(long)StringToInteger(v);
   if(!NextSetting(lines,i,"RequireNamedTrendline",v) || v!=(offeredActionForDecode=="trendline"?"true":"false")) return false;
   s.vRequireNamedTrendline=(v=="true");
   if(offeredActionForDecode=="trendline")
   {
      if(!NextSetting(lines,i,"Direction",v) || (v!="0" && v!="1")) return false;
      s.vDirection=(TL_Direction)StringToInteger(v);
   }
   if(offeredActionForDecode=="ema_bounce")
   {
      if(!NextSetting(lines,i,"UseDualEMA",v) || v!="false") return false;
      s.vUseDualEMA=(v=="true");
   }
   if(offeredActionForDecode=="ema_bounce")
   {
      if(!NextSetting(lines,i,"TrendEMAPeriod",v) || !ParseNonnegativeLongStrict(v,number) || number>2147483647) return false;
      s.vTrendEMAPeriod=(int)StringToInteger(v);
   }
   if(offeredActionForDecode=="ema_bounce")
   {
      if(!NextSetting(lines,i,"EmaEntryOffsetPoints",v) || !PlanNumber(v)) return false;
      s.vEmaEntryOffsetPoints=StringToDouble(v);
   }
   if(!NextSetting(lines,i,"RiskAUD_Target",v) || !PlanNumber(v)) return false;
   s.vRiskAUD_Target=StringToDouble(v);
   if(!NextSetting(lines,i,"RiskAUD_Min",v) || !PlanNumber(v)) return false;
   s.vRiskAUD_Min=StringToDouble(v);
   if(!NextSetting(lines,i,"RiskAUD_Max",v) || !PlanNumber(v)) return false;
   s.vRiskAUD_Max=StringToDouble(v);
   if(!NextSetting(lines,i,"IncludeCommissionInRisk",v) || v!="true") return false;
   s.vIncludeCommissionInRisk=(v=="true");
   if(!NextSetting(lines,i,"CommissionPerLotPerSide",v) || !PlanNumber(v)) return false;
   s.vCommissionPerLotPerSide=StringToDouble(v);
   if(!NextSetting(lines,i,"RiskSlippageBufferPoints",v) || !ParseNonnegativeLongStrict(v,number) || number>2147483647) return false;
   s.vRiskSlippageBufferPoints=(int)StringToInteger(v);
   if(!NextSetting(lines,i,"SlippagePoints",v) || !ParseNonnegativeLongStrict(v,number) || number>2147483647) return false;
   s.vSlippagePoints=(int)StringToInteger(v);
   if(!NextSetting(lines,i,"AutoFitRiskSlippageBuffer",v) || v!="true") return false;
   s.vAutoFitRiskSlippageBuffer=(v=="true");
   if(!NextSetting(lines,i,"UsePriceDistanceInputs",v) || v!="true") return false;
   s.vUsePriceDistanceInputs=(v=="true");
   if(!NextSetting(lines,i,"PresetAccountType",v) || (v!="standard" && v!="razor")) return false;
   s.vPresetAccountType=v;
   if(!NextSetting(lines,i,"DistanceSymbol",v) || v=="") return false;
   s.vDistanceSymbol=v;
   if(!NextSetting(lines,i,"SL_PriceDistance",v) || !PlanNumber(v)) return false;
   s.vSL_PriceDistance=StringToDouble(v);
   if(!NextSetting(lines,i,"TP_PriceDistance",v) || !PlanNumber(v)) return false;
   s.vTP_PriceDistance=StringToDouble(v);
   if(!NextSetting(lines,i,"SL_DistancePoints",v) || v!="0") return false;
   s.vSL_DistancePoints=(int)StringToInteger(v);
   if(!NextSetting(lines,i,"AutoTP_NetRR_Enabled",v) || (v!="true" && v!="false")) return false;
   s.vAutoTP_NetRR_Enabled=(v=="true");
   if(!NextSetting(lines,i,"AutoTP_SafetyPoints",v) || v!="0") return false;
   s.vAutoTP_SafetyPoints=(int)StringToInteger(v);
   if(s.vAutoTP_NetRR_Enabled)
   {
      if(!NextSetting(lines,i,"NetRR_Target",v) || !PlanNumber(v)) return false;
      s.vNetRR_Target=StringToDouble(v);
   }
   if(!NextSetting(lines,i,"TP_DistancePoints",v) || v!="0") return false;
   s.vTP_DistancePoints=(int)StringToInteger(v);
   if(offeredActionForDecode=="limit")
   {
      if(!NextSetting(lines,i,"StandardLimitSide",v) || (v!="0" && v!="1")) return false;
      s.vStandardLimitSide=(StandardLimitDirection)StringToInteger(v);
   }
   if(offeredActionForDecode=="limit")
   {
      if(!NextSetting(lines,i,"StandardLimitEntryPrice",v) || !PlanNumber(v)) return false;
      s.vStandardLimitEntryPrice=StringToDouble(v);
   }
   if(offeredActionForDecode=="market")
   {
      if(!NextSetting(lines,i,"StandardMarketSide",v) || (v!="0" && v!="1")) return false;
      s.vStandardMarketSide=(StandardMarketDirection)StringToInteger(v);
   }
   if(offeredActionForDecode=="market")
   {
      if(!NextSetting(lines,i,"StandardMarketExecutionToken",v) || v=="") return false;
      s.vStandardMarketExecutionToken=v;
   }
   if(!NextSetting(lines,i,"MagicNumber",v) || v!=IntegerToString(MagicNumber)) return false;
   if(!NextSetting(lines,i,"EnforceOneTradeAtATime",v) || v!="true") return false;
   s.vEnforceOneTradeAtATime=(v=="true");
   return i==ArraySize(lines) && s.vRiskAUD_Target>0 && s.vRiskAUD_Min==s.vRiskAUD_Target &&
          s.vRiskAUD_Max>=s.vRiskAUD_Target && s.vSL_PriceDistance>0 && s.vTP_PriceDistance>0 &&
          (s.vPresetAccountType!="standard" || s.vCommissionPerLotPerSide==0) &&
          (!s.vAutoTP_NetRR_Enabled || s.vNetRR_Target>0) &&
          (offeredActionForDecode!="ema_bounce" || s.vTrendEMAPeriod>0);
}

// Hold the current file open without delete sharing through command dispatch.
// A replacement can run either before this read or after this click completes.
int ReadOfferedPlan(int &generationHandle)
{
   string path=TraderControlNamespace()+"."+g_traderControlAttachment+".plan";
   int h=FileOpen(path,FILE_READ|FILE_BIN|FILE_COMMON|FILE_SHARE_READ);
   if(h==INVALID_HANDLE)
   {
      if(handoffSeen || FileIsExist(path,FILE_COMMON)) { handoffSeen=true; offeredReason="Handoff plan unavailable."; }
      return INVALID_HANDLE;
   }
   handoffSeen=true;
   offeredReason="Malformed Trader plan."; offeredId=""; offeredAction=""; offeredContext=""; offeredHash="";
   ulong size=FileSize(h);
   if(size==0 || size>16384) return h;
   uchar bytes[],key[],digest[];
   if(FileReadArray(h,bytes,0,(int)size)!=size || CryptEncode(CRYPT_HASH_SHA256,bytes,key,digest)!=32) return h;
   for(int n=0;n<32;n++) offeredHash+=StringFormat("%02x",digest[n]);
   string content=CharArrayToString(bytes,0,(int)size,CP_UTF8);
   StringReplace(content,"\r\n","\n");
   if(StringSubstr(content,StringLen(content)-1)!="\n") return h;
   string lines[];
   if(StringSplit(StringSubstr(content,0,StringLen(content)-1),'\n',lines)<16) return h;
   offeredId=lines[1]; offeredContext=lines[2]; offeredAction=lines[3];
   string latest="LTT.Trader."+FileNameOnly(TerminalInfoString(TERMINAL_DATA_PATH))+".latest";
   generationHandle=FileOpen(latest,FILE_READ|FILE_TXT|FILE_ANSI|FILE_COMMON|FILE_SHARE_READ);
   if(generationHandle==INVALID_HANDLE || FileSize(generationHandle)>24 || FileReadString(generationHandle)!=lines[0])
   { offeredReason="Calculation superseded or unavailable."; return h; }
   long expires=0;
   if(!IsDesktopCommandIdValid(offeredId) || !IsDesktopActionAllowed(offeredAction) ||
      !ParseNonnegativeLongStrict(lines[14],expires) || offeredContext=="") return h;
   if(lines[4]!=g_traderControlInstanceId || lines[5]!=g_traderControlAttachment || lines[6]!=g_traderControlOwnerId ||
      lines[7]!=(string)AccountInfoInteger(ACCOUNT_LOGIN) || lines[8]!=AccountInfoString(ACCOUNT_SERVER) ||
      lines[9]!=PlanAccountMode() || lines[10]!=(string)ChartID() || lines[11]!=_Symbol ||
      lines[12]!=(string)g_traderControlTerminalPid || lines[13]!=(string)g_traderControlTerminalCreationTime)
   { offeredReason="Trader attachment or account changed."; return h; }
   if(TimeGMT()>=expires) { offeredReason="Plan expired. Calculate again."; return h; }
   if(!DecodePlanSettings(lines,15,offeredSettings,offeredAction)) return h;
   if(FileIsExist(TraderControlInFlightFile(),FILE_COMMON))
   { offeredReason=DesktopReconciliationBlock(); return h; }
   if(FileIsExist(TraderControlConsumedFile(offeredId),FILE_COMMON))
   { offeredReason="This plan has already been used."; return h; }
   ulong ticket=0; string why="";
   if(emaOrder.ticket!=0 || PositionSelect(_Symbol) || HasBlockingPendingOrderForMarket(ticket))
   { offeredReason="Existing position or pending ticket must finish first."; return h; }
   if(g_trendName!="")
   {
      TrendlineLifecycleRecord record;
      if(!LoadTrendlineLifecycleRecord(record,why) || (record.exists && record.working))
      { offeredReason="Existing trendline lifecycle is active or unresolved."; return h; }
   }
   offeredReason="";
   return h;
}

string TrackedPlanFile(const string id) { return TraderControlNamespace()+".accepted."+id+".plan"; }

bool RestoreTrackedPlan(const string id,const string expectedHash,const string action)
{
   if(!IsDesktopCommandIdValid(id) || StringLen(expectedHash)!=64) return false;
   int h=FileOpen(TrackedPlanFile(id),FILE_READ|FILE_BIN|FILE_COMMON|FILE_SHARE_READ);
   if(h==INVALID_HANDLE) return false;
   ulong size=FileSize(h);
   uchar bytes[],key[],digest[];
   bool complete=size>0 && size<=16384 && FileReadArray(h,bytes,0,(int)size)==size;
   FileClose(h);
   if(!complete || CryptEncode(CRYPT_HASH_SHA256,bytes,key,digest)!=32) return false;
   string hash="";
   for(int n=0;n<32;n++) hash+=StringFormat("%02x",digest[n]);
   if(hash!=expectedHash) return false;
   string content=CharArrayToString(bytes,0,(int)size,CP_UTF8), lines[];
   StringReplace(content,"\r\n","\n");
   if(StringSplit(StringSubstr(content,0,StringLen(content)-1),'\n',lines)<16 || lines[1]!=id ||
      lines[3]!=action || lines[6]!=g_traderControlOwnerId || lines[11]!=_Symbol) return false;
   DesktopPlanSettings restored;
   if(!DecodePlanSettings(lines,15,restored,action)) return false;
   activeSettings=restored; activePlanId=id; activePlanHash=hash;
   trade.SetDeviationInPoints(SlippagePoints);
   return true;
}



bool ConsumeRejectedTrendline(const string id,const string comment,string &why)
{
   string origin=ReadDesktopRecord(TraderControlActiveTrendlineFile(),512), fields[];
   if(origin=="") { why="The rejected trendline has no retained line identity."; return false; }
   DesktopPlanSettings savedSettings=activeSettings;
   string savedId=activePlanId,savedHash=activePlanHash,savedLine=g_trendName;
   if(StringFind(origin,"LTTPLAN ")==0)
   {
      if(StringSplit(origin,' ',fields)!=3 || fields[1]!=id || !RestoreTrackedPlan(id,fields[2],"trendline"))
      { why="The rejected command's accepted trendline plan could not be verified."; return false; }
      g_trendName=TrendlineObjectName;
   }
   else g_trendName=origin;
   TrendlineLifecycleRecord record;
   bool verified=LoadTrendlineLifecycleRecord(record,why) && record.exists && !record.legacyPreflight &&
                 !record.replacing && record.ticket==0 && record.expiration==0 &&
                 record.generation==record.blockedGeneration && record.orderComment==comment &&
                 comment==TrendlineOrderComment(record.generation);
   if(verified && record.working)
   {
      TrendlineLifecycleRecord consumed=record;
      consumed.working=false;
      verified=PersistTrendlineLifecycleRecord(record,consumed,why);
   }
   activeSettings=savedSettings;
   activePlanId=savedId; activePlanHash=savedHash; g_trendName=savedLine;
   trade.SetDeviationInPoints(SlippagePoints);
   if(!verified && why=="") why="The retained trendline generation could not be verified as the rejected reservation.";
   return verified;
}

bool ReconcileLegacyDesktopRejection(const string id,const long consumedAt,string &why)
{
   string filename=TraderControlNamespace()+".legacy-reject."+id+".txt", f[];
   string proof=ReadDesktopRecord(filename,512);
   if(StringSplit(proof,'|',f)!=8 || f[0]!="TraderLegacyMarketClosed1" ||
      f[1]!=id || f[2]!=g_traderControlOwnerId || StringLen(f[3])!=64 ||
      f[4]!=(string)consumedAt ||
      !VerifyCommonText(TraderControlActiveTrendlineFile(),"LTTPLAN "+id+" "+f[3],why)) return false;
   long generation=0, type=0;
   if(!ParseNonnegativeLongStrict(f[6],generation) || generation<=0 ||
      !ParseNonnegativeLongStrict(f[7],type) ||
      (type!=ORDER_TYPE_BUY_LIMIT && type!=ORDER_TYPE_SELL_LIMIT)) return false;

   // Bind the broker proof to the original plan, not the next offered line
   // or settings on a reattached chart.
   DesktopPlanSettings savedSettings=activeSettings;
   string savedId=activePlanId, savedHash=activePlanHash, savedLine=g_trendName;
   if(!RestoreTrackedPlan(id,f[3],"trendline")) return false;
   g_trendName=TrendlineObjectName;
   TrendlineLifecycleRecord record;
   bool owned=RequireNamedTrendline && g_trendName!="" && f[5]==TrendlineLifecycleFingerprint() &&
      LoadTrendlineLifecycleRecord(record,why) && record.exists && !record.legacyPreflight &&
      !record.replacing && record.ticket==0 && record.expiration==0 && record.generation==generation &&
      record.blockedGeneration==generation && record.orderType==type &&
      record.orderComment==TrendlineOrderComment(generation) &&
      NoDesktopAcceptanceEvidence(record.orderComment,why);
   activeSettings=savedSettings;
   activePlanId=savedId; activePlanHash=savedHash; g_trendName=savedLine;
   trade.SetDeviationInPoints(SlippagePoints);
   if(!owned) return false;

   DesktopTraderResult result;
   result.commandId=id; result.action="trendline"; result.orderComment=record.orderComment;
   SetDesktopResult(result,"rejected","Verified MT5 logs show market closed (10018), without a broker ticket. Calculate a fresh plan.",
                    TRADE_RETCODE_MARKET_CLOSED);
   if(!PublishDesktopOutcome(result)) return false;
   WriteDesktopTraderResult(result);
   return true;
}

bool ActivateOfferedPlan(string &why)
{
   if(!handoffSeen) return true;
   if(offeredReason!="") { why=offeredReason; return false; }
   if(offeredAction=="ema_bounce" || offeredAction=="trendline")
   {
      string pending=TraderControlNamespace()+"."+g_traderControlAttachment+".plan";
      if(!FileCopy(pending,FILE_COMMON,TrackedPlanFile(offeredId),FILE_COMMON))
      { why="Cannot preserve the exact working plan for reconnect."; return false; }
   }
   if(offeredAction=="ema_bounce")
   {
      int handle=iMA(_Symbol,_Period,offeredSettings.vTrendEMAPeriod,0,MODE_EMA,PRICE_CLOSE);
      if(handle==INVALID_HANDLE) { why="EMA indicator is unavailable."; return false; }
      if(hTrend!=INVALID_HANDLE) IndicatorRelease(hTrend);
      hTrend=handle;
   }
   activeSettings=offeredSettings;
   activePlanId=offeredId; activePlanHash=offeredHash;
   g_expireAt=0; g_trendName=""; g_portablePresetActionActivated=false;
   trade.SetDeviationInPoints(SlippagePoints);
   return true;
}

void DispatchDesktopTraderCommand(const DesktopTraderCommand &command)
{
   string why = "";
   DesktopTraderResult result;
   result.commandId = command.commandId;
   result.action = command.action;
   SetDesktopResult(result, "blocked", "Command was not dispatched.");
   bool alreadyConsumed = false;
   if(!ConsumeDesktopTraderCommand(command, alreadyConsumed, why))
   {
      if(!alreadyConsumed)
      { SetDesktopResult(result, "blocked", why); WriteDesktopTraderResult(result); }
      return;
   }
   // The durable per-command marker above is verified before any broker request.
   if(!OrdersEnabled)
      SetDesktopResult(result, "blocked", "OrdersEnabled is false; command consumed without submission.");
   else if(FileIsExist(TraderControlInFlightFile(),FILE_COMMON))
      SetDesktopResult(result,"blocked",DesktopReconciliationBlock());
   else if(!ActivateOfferedPlan(why)) SetDesktopResult(result,"blocked",why);
   else if(!PublishVerifiedCommonSnapshot(TraderControlInFlightFile(),command.commandId,why))
      SetDesktopResult(result,"blocked","Cannot persist the pending action: "+why);
   else if(command.action == "market") ExecuteDesktopMarket(command.commandId, result);
   else if(command.action == "limit") ExecuteDesktopLimit(result);
   else if(command.action == "trendline") ExecuteDesktopTrendline(result);
   else if(command.action == "ema_bounce") ExecuteDesktopEmaBounce(result);
   else SetDesktopResult(result, "blocked", "Unknown desktop action.");
   if(UsePriceDistanceInputs &&
      (result.outcome == "accepted" || result.outcome == "uncertain"))
      g_portablePresetActionActivated = true;
   if(VerifyCommonText(TraderControlInFlightFile(),command.commandId,why))
   {
      bool outcomeStored=PublishDesktopOutcome(result);
      ReconcileDesktopAction();
      if(result.outcome=="rejected" && FileIsExist(TraderControlInFlightFile(),FILE_COMMON))
         SetDesktopResult(result,"uncertain","Broker reported rejection. Execution remains blocked until its exact outcome can be saved and checked. "+
                          (outcomeStored ? desktopReconciliationWhy : "Could not save the command outcome."),result.retcode,result.ticket);
   }
   WriteDesktopTraderResult(result);
}

void RefreshDesktopReconciliation()
{
   if(!FileIsExist(TraderControlInFlightFile(),FILE_COMMON)) return;
   string why;
   int gate=INVALID_HANDLE;
   if(!AcquireDesktopCommandGate(gate,why)) return;
   ReconcileDesktopAction();
   FileClose(gate);
}

void HandleDesktopTraderCommand()
{
   if(!UseDesktopTraderControls || !g_traderControlReady) return;
   if(UsePriceDistanceInputs && !OrdersEnabled) return;
   DesktopTraderCommand command;
   string why;
   if(!ReadDesktopTraderCommand(command,why))
   {
      if(why=="") return;
      static string lastRejected="";
      string key=command.commandId+"|"+why;
      if(key==lastRejected) return;
      lastRejected=key;
      DesktopTraderResult rejected;
      rejected.commandId=IsDesktopCommandIdValid(command.commandId) ? command.commandId : "invalid";
      rejected.action=IsDesktopActionAllowed(command.action) ? command.action : "unknown";
      SetDesktopResult(rejected,"blocked",why);
      WriteDesktopTraderResult(rejected);
      return;
   }
   int gate=INVALID_HANDLE;
   if(!AcquireDesktopCommandGate(gate,why)) return;
   if(TraderControlAccountMatches()) DispatchDesktopTraderCommand(command);
   FileClose(gate);
}

string IsoTimeUTC(datetime value)
{
   MqlDateTime dt;
   TimeToStruct(value, dt);
   return StringFormat("%04d-%02d-%02dT%02d:%02d:%02dZ",
                       dt.year, dt.mon, dt.day, dt.hour, dt.min, dt.sec);
}

string FileNameOnly(string path)
{
   string normalized = path;
   StringReplace(normalized, "/", "\\");
   int lastSlash = -1;
   int len = StringLen(normalized);
   for(int i = len - 1; i >= 0; i--)
   {
      if(StringGetCharacter(normalized, i) == 92)
      {
         lastSlash = i;
         break;
      }
   }
   if(lastSlash >= 0 && lastSlash < len - 1)
      return StringSubstr(normalized, lastSlash + 1);
   if(normalized == "")
      return "pepperstone_spreads_latest.json";
   return normalized;
}

bool TryGetPepperstoneBidAsk(const string symbol, double &bid, double &ask)
{
   bid = 0.0;
   ask = 0.0;

   MqlTick tick;
   if(SymbolInfoTick(symbol, tick))
   {
      if(tick.bid > 0.0 && tick.ask > 0.0)
      {
         bid = tick.bid;
         ask = tick.ask;
         return true;
      }
   }

   bid = SymbolInfoDouble(symbol, SYMBOL_BID);
   ask = SymbolInfoDouble(symbol, SYMBOL_ASK);
   return (bid > 0.0 && ask > 0.0);
}

void AppendPepperstoneSpreadJsonEntry(const string symbol, const string mt5Symbol, const string generated, string &entries, int &written)
{
   double bid = 0.0;
   double ask = 0.0;
   MqlTick quoteTick;
   bool tickRead=SymbolInfoTick(mt5Symbol, quoteTick);
   bool available=tickRead && quoteTick.bid>0.0 && quoteTick.ask>=quoteTick.bid;
   if(available){bid=quoteTick.bid;ask=quoteTick.ask;}
   int symbolSpread = (int)SymbolInfoInteger(mt5Symbol, SYMBOL_SPREAD);

   if(written > 0) entries += ",\n";

   double midpoint = (ask + bid) / 2.0;
   double spreadPct = midpoint>0.0 ? ((ask-bid)/midpoint)*100.0 : 0.0;
   int digits = (int)SymbolInfoInteger(mt5Symbol, SYMBOL_DIGITS);
   double point = SymbolInfoDouble(mt5Symbol, SYMBOL_POINT);
   double spreadPoints = point > 0.0 ? ((ask - bid) / point) : 0.0;

   entries += StringFormat(
      "    {\"symbol\":\"%s\",\"mt5_symbol\":\"%s\",\"available\":%s,\"bid\":%s,\"ask\":%s,\"spread_pct\":%s,\"spread_points\":%s,\"symbol_spread\":%d,\"digits\":%d,\"point\":%s,\"timestamp\":\"%s\"}",
      JsonEscape(symbol),
      JsonEscape(mt5Symbol),
      (available ? "true" : "false"),
      DoubleToString(bid, digits),
      DoubleToString(ask, digits),
      DoubleToString(spreadPct, 10),
      DoubleToString(spreadPoints, 2),
      symbolSpread,
      digits,
      DoubleToString(point, 10),
      generated
   );
   long stops=0, freeze=0;
   bool stopsOk=SymbolInfoInteger(mt5Symbol, SYMBOL_TRADE_STOPS_LEVEL, stops);
   bool freezeOk=SymbolInfoInteger(mt5Symbol, SYMBOL_TRADE_FREEZE_LEVEL, freeze);
   datetime serverNow=TimeTradeServer();
   bool quoteKnown=TerminalInfoInteger(TERMINAL_CONNECTED)!=0 && available && tickRead && quoteTick.time>0 && serverNow>=quoteTick.time;
   string quoteStamp="null";
   if(quoteKnown) quoteStamp="\""+IsoTimeUTC(TimeGMT()-(serverNow-quoteTick.time))+"\"";
   // Preserve schema-1 fields; new readers require successful level reads and the symbol tick's age.
   entries=StringSubstr(entries,0,StringLen(entries)-1);
   entries+=",\"stops_level\":"+(stopsOk ? IntegerToString(stops) : "null");
   entries+=",\"freeze_level\":"+(freezeOk ? IntegerToString(freeze) : "null");
   entries+=",\"trade_tick_size\":"+DoubleToString(SymbolInfoDouble(mt5Symbol,SYMBOL_TRADE_TICK_SIZE),10);
   entries+=",\"minimum_lot\":"+DoubleToString(SymbolInfoDouble(mt5Symbol,SYMBOL_VOLUME_MIN),8);
   entries+=",\"volume_step\":"+DoubleToString(SymbolInfoDouble(mt5Symbol,SYMBOL_VOLUME_STEP),8);
   entries+=",\"maximum_lot\":"+DoubleToString(SymbolInfoDouble(mt5Symbol,SYMBOL_VOLUME_MAX),8);
   entries+=",\"tick_value\":"+DoubleToString(SymbolInfoDouble(mt5Symbol,SYMBOL_TRADE_TICK_VALUE),10);
   entries+=",\"quote_timestamp\":"+quoteStamp+"}";
   written++;
}

string BuildPepperstoneSpreadJson(datetime generatedAt)
{
   string generated = IsoTimeUTC(generatedAt);
   string entries = "";
   int written = 0;
   int marketWatchCount = SymbolsTotal(true);
   Print(EA_COMMENT, ": Pepperstone Market Watch symbols found: ", IntegerToString(marketWatchCount));

   if(marketWatchCount > 0)
   {
      for(int i = 0; i < marketWatchCount; i++)
      {
         string mt5Symbol = SymbolName(i, true);
         mt5Symbol = TrimText(mt5Symbol);
         if(mt5Symbol == "") continue;
         SymbolSelect(mt5Symbol, true);
         AppendPepperstoneSpreadJsonEntry(mt5Symbol, mt5Symbol, generated, entries, written);
      }
      Print(EA_COMMENT, ": Pepperstone spread export wrote ", IntegerToString(written), " of ", IntegerToString(marketWatchCount), " Market Watch symbols");
   }
   else
   {
      string tokens[];
      int count = StringSplit(PepperstoneSpreadExportSymbols, ',', tokens);
      for(int i = 0; i < count; i++)
      {
         string symbol = NormalizePepperstoneSpreadSymbol(tokens[i]);
         if(symbol == "") continue;

         string mt5Symbol = ResolvePepperstoneSpreadSymbol(tokens[i]);
         if(mt5Symbol == "")
         {
            if(written > 0) entries += ",\n";
            entries += StringFormat(
               "    {\"symbol\":\"%s\",\"mt5_symbol\":\"\",\"available\":false,\"error\":\"no matching MT5 symbol was found\",\"timestamp\":\"%s\"}",
               JsonEscape(symbol),
               generated
            );
            written++;
            continue;
         }

         SymbolSelect(mt5Symbol, true);
         AppendPepperstoneSpreadJsonEntry(symbol, mt5Symbol, generated, entries, written);
      }
      Print(EA_COMMENT, ": Pepperstone spread export wrote ", IntegerToString(written), " configured fallback symbols");
   }

   g_lastPepperstoneSpreadExportSymbolCount = written;
   if(written == 0)
      Print(EA_COMMENT, ": Pepperstone spread export produced zero symbols. Check Market Watch availability.");

   string json = "{\n";
   json += "  \"version\": 1,\n";
   json += "  \"broker\": \"pepperstone\",\n";
   json += "  \"generated_at\": \"" + generated + "\",\n";
   json += "  \"symbol_count\": " + IntegerToString(written) + ",\n";
   json += "  \"account\": {\n";
   json += "    \"server\": \"" + JsonEscape(AccountInfoString(ACCOUNT_SERVER)) + "\",\n";
   json += "    \"company\": \"" + JsonEscape(AccountInfoString(ACCOUNT_COMPANY)) + "\",\n";
   string mode="unknown";
   if(TerminalInfoInteger(TERMINAL_CONNECTED)!=0)
   {
      long accountMode=AccountInfoInteger(ACCOUNT_TRADE_MODE);
      if(accountMode==ACCOUNT_TRADE_MODE_DEMO) mode="demo";
      else if(accountMode==ACCOUNT_TRADE_MODE_REAL) mode="live";
   }
   json += "    \"mode\": \""+mode+"\",\n";
   json += "    \"currency\": \""+JsonEscape(AccountInfoString(ACCOUNT_CURRENCY))+"\",\n";
   json += "    \"login\": \"redacted\"\n";
   json += "  },\n";
   json += "  \"symbols\": [\n" + entries + "\n  ]\n";
   json += "}\n";
   return json;
}

bool WritePepperstoneSpreadFile(const string requestedPath, const string contents, string &resolvedPath)
{
   ResetLastError();
   int handle = FileOpen(requestedPath, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle != INVALID_HANDLE)
   {
      FileWriteString(handle, contents);
      FileClose(handle);
      resolvedPath = requestedPath;
      return true;
   }

   int absoluteError = GetLastError();
   ResetLastError();
   string fallbackName = FileNameOnly(requestedPath);
   handle = FileOpen(fallbackName, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      int fallbackError = GetLastError();
      Print(EA_COMMENT, ": Pepperstone spread export failed. requested=", requestedPath,
            " absolute_error=", absoluteError, " fallback_error=", fallbackError);
      return false;
   }

   FileWriteString(handle, contents);
   FileClose(handle);
   resolvedPath = TerminalInfoString(TERMINAL_DATA_PATH) + "\\MQL5\\Files\\" + fallbackName;
   Print(EA_COMMENT, ": MT5 blocked the requested absolute spread export path. Wrote fallback file instead: ", resolvedPath);
   return true;
}

void MaybeExportPepperstoneSpreads(const bool force=false)
{
   if(!EnablePepperstoneSpreadExport)
   {
      if(force)
         Print(EA_COMMENT, ": Pepperstone spread export is disabled.");
      return;
   }
   int interval = PepperstoneSpreadExportIntervalSeconds;
   if(interval < 1) interval = 1;
   if(TerminalInfoInteger(TERMINAL_CONNECTED)!=0 && interval>30) interval=30;
   datetime now = TimeGMT();
   if(!force && g_lastPepperstoneSpreadExport > 0 && (now - g_lastPepperstoneSpreadExport) < interval)
      return;

   g_lastPepperstoneSpreadExport = now;
   string payload = BuildPepperstoneSpreadJson(now);
   string writtenPath = "";
   if(WritePepperstoneSpreadFile(PepperstoneSpreadExportPath, payload, writtenPath))
   {
      if(g_lastPepperstoneSpreadExportSymbolCount <= 0)
         Print(EA_COMMENT, ": Pepperstone spread export succeeded but wrote zero symbols to ", writtenPath);
      else
         Print(EA_COMMENT, ": Pepperstone spread export wrote ", IntegerToString(g_lastPepperstoneSpreadExportSymbolCount), " symbols to ", writtenPath);
   }
   else
   {
      Print(EA_COMMENT, ": Pepperstone spread export failed. No file was written.");
   }
}

int InitializeEmaBounce()
{
   if(!ValidateEmaBouncePeriods()) return INIT_PARAMETERS_INCORRECT;
   if(UseDualEMA)
   {
      hFast = iMA(_Symbol, _Period, FastEMAPeriod, 0, MODE_EMA, PRICE_CLOSE);
      hSlow = iMA(_Symbol, _Period, SlowEMAPeriod, 0, MODE_EMA, PRICE_CLOSE);
      if(hFast == INVALID_HANDLE || hSlow == INVALID_HANDLE) return INIT_FAILED;
   }
   else
   {
      hTrend = iMA(_Symbol, _Period, TrendEMAPeriod, 0, MODE_EMA, PRICE_CLOSE);
      if(hTrend == INVALID_HANDLE) return INIT_FAILED;
   }
   return INIT_SUCCEEDED;
}

int OnInit()
{
   LoadManualInputs(activeSettings);
   trade.SetDeviationInPoints(SlippagePoints);
   trade.SetExpertMagicNumber(MagicNumber);
   g_traderControlAccountObserved = GetTickCount64();
   g_traderControlAccountLogin = AccountInfoInteger(ACCOUNT_LOGIN);
   g_traderControlAccountServer = AccountInfoString(ACCOUNT_SERVER);
   // The instance namespace stays stable for durable state; commands bind to this initialization.
   string attachmentKey = "TCA." + TraderControlOwnerId();
   double generation = GlobalVariableGet(attachmentKey) + 1.0;
   GlobalVariableSet(attachmentKey,generation);
   g_traderControlAttachment = (string)g_traderControlAccountObserved + "-" + DoubleToString(generation,0);
   g_traderControlInstanceId = TraderControlInstanceId();
   g_traderControlOwnerId = TraderControlOwnerId();
   string terminalProcessWhy = "";
   if(!TraderControlTerminalProcessIdentity(g_traderControlTerminalPid,
                                            g_traderControlTerminalCreationTime,
                                            terminalProcessWhy))
      Print(EA_COMMENT, ": ", terminalProcessWhy);
   PublishDesktopAccount(true);
   PublishDesktopLifecycle();
   g_portablePresetInitializedAt = TimeGMT();
   // An account reconnect can reinitialize this attachment. A fresh preset stays idle.
   g_portablePresetActionActivated = RestoreEmaReconnectHandoff((long)generation);

   g_lastBarTime = iTime(_Symbol, _Period, 0);

   // Always run a one-second timer so cancels happen even when market is quiet/no ticks.
   EventSetTimer(1);
   Print(EA_COMMENT, ": EA version ", EA_VERSION);
   Print(EA_COMMENT, ": EnablePepperstoneSpreadExport=", (EnablePepperstoneSpreadExport ? "true" : "false"));
   Print(EA_COMMENT, ": PepperstoneSpreadExportIntervalSeconds=", IntegerToString(PepperstoneSpreadExportIntervalSeconds));
   Print(EA_COMMENT, ": PepperstoneSpreadExportSymbols=", PepperstoneSpreadExportSymbols);
   Print(EA_COMMENT, ": PepperstoneSpreadExportPath requested=", PepperstoneSpreadExportPath);
   Print(EA_COMMENT, ": TERMINAL_DATA_PATH=", TerminalInfoString(TERMINAL_DATA_PATH));
   Print(EA_COMMENT, ": Expected fallback MQL5\\Files path=", TerminalInfoString(TERMINAL_DATA_PATH), "\\MQL5\\Files\\", FileNameOnly(PepperstoneSpreadExportPath));
   MaybeExportPepperstoneSpreads(true);
   if(UsePriceDistanceInputs) g_trendName = "";
   else RefreshTrendlineNameFromInputs();
   if(UseDesktopTraderControls) LoadDesktopActiveTrendline();

   // Desktop mode exposes EMA Bounce regardless of the legacy Strategy selector.
   if(UseDesktopTraderControls || Strategy == STRAT_EMA_BOUNCE)
   {
      int emaStatus = InitializeEmaBounce();
      if(emaStatus != INIT_SUCCEEDED) return emaStatus;
   }

   if(UseDesktopTraderControls)
   {
      ObjectDelete(0, STANDARD_MARKET_EXECUTE_BUTTON);
      g_traderControlReady = false;
      g_traderControlReason = "Desktop controls are initializing; execution is disabled.";
      WriteDesktopTraderStatus();
      string launchReason = "";
      g_traderControlReady = LaunchDesktopTraderControls(launchReason);
      g_traderControlReason = launchReason;
      if(UsePriceDistanceInputs)
      {
         WriteDesktopTraderStatus();
         Print(EA_COMMENT, ": portable price-distance preset loaded inactive; review, enable OrdersEnabled, then use a fresh Trader Controls command.");
         return INIT_SUCCEEDED;
      }
      MaintainDesktopTrendlineLifecycle("OnInit desktop maintenance");
      WriteDesktopTraderStatus();
      Print(EA_COMMENT, ": desktop_control ready=", (g_traderControlReady ? "true" : "false"),
            " instance=", g_traderControlInstanceId, " reason=", g_traderControlReason);
      return INIT_SUCCEEDED;
   }

   // Portable price-distance presets require the desktop command workflow even
   // if a user changes OrdersEnabled in Inputs; loading never starts legacy work.
   if(UsePriceDistanceInputs)
   {
      ObjectDelete(0, STANDARD_MARKET_EXECUTE_BUTTON);
      Print(EA_COMMENT, ": portable price-distance preset requires an explicit desktop command; no legacy plan was activated.");
      return INIT_SUCCEEDED;
   }

    // A valid named trendline is deliberately not enough to submit an order.
    // The durable generation gate makes an explicit arm/re-arm one-shot.
    if(Strategy == STRAT_TRENDLINE_LIMIT)
    {
      if(!TrendlineShouldBeActive())
      {
         CancelExactTrendlineLifecyclePending("OnInit inactive");
      }
      else
      {
          MaintainTrendlineLifecycle("OnInit");
      }
   }
   else if(Strategy == STRAT_STANDARD_LIMIT)
   {
      if(!StandardLimitShouldBeActive())
      {
         Print(EA_COMMENT, ": Standard limit strategy inactive/invalid on init. Cancelling pending orders.");
         CancelAllPendingByMagic();
      }
      else
      {
         MaintainStandardLimit("OnInit");
      }
   }
   else if(Strategy == STRAT_STANDARD_MARKET)
   {
      Print(EA_COMMENT, ": Standard Market loaded for ", _Symbol, ". Review account/side and click EXECUTE; no automatic order is sent.");
      RefreshStandardMarketExecuteButton();
   }
   else
   {
      // EMA strategy: nothing to place on init; it triggers on new-bar signal
      // If OrdersEnabled is false, do nothing (no pending orders expected here).
   }

   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(reason == REASON_ACCOUNT) SaveEmaReconnectHandoff();
   if(reason == REASON_ACCOUNT && !TraderControlAccountMatches()) PublishDesktopAccount(true);
   if(UseDesktopTraderControls)
   {
      g_traderControlReady = false;
      g_traderControlReason = "EA instance disconnected.";
      WriteDesktopTraderStatus();
   }
   EventKillTimer();
   if(hFast  != INVALID_HANDLE) IndicatorRelease(hFast);
   if(hSlow  != INVALID_HANDLE) IndicatorRelease(hSlow);
   if(hTrend != INVALID_HANDLE) IndicatorRelease(hTrend);
   ObjectDelete(0, STANDARD_MARKET_EXECUTE_BUTTON);
}

void OnChartEvent(const int id, const long &lparam, const double &dparam, const string &sparam)
{
   if(!UseDesktopTraderControls && id == CHARTEVENT_OBJECT_CLICK &&
      sparam == STANDARD_MARKET_EXECUTE_BUTTON && Strategy == STRAT_STANDARD_MARKET)
      ExecuteStandardMarketOnce();
}

void OnTick()
{
   if(UsePriceDistanceInputs &&
      (!UseDesktopTraderControls || !g_portablePresetActionActivated)) return;

   if(UseDesktopTraderControls)
   {
      MaintainDesktopEmaOrder();
      MaintainDesktopTrendlineLifecycle("OnTick desktop maintenance");
      return;
   }

   // If orders are disabled at any time, make sure trendline pendings are gone.
   if(!OrdersEnabled)
   {
      if(Strategy == STRAT_TRENDLINE_LIMIT)
      {
         RefreshTrendlineNameFromInputs();
         CancelExactTrendlineLifecyclePending("OnTick orders_disabled");
      }
      else if(Strategy == STRAT_STANDARD_LIMIT) CancelAllPendingByMagic();
      return;
   }

   // Trendline: if name is cleared/invalid OR object was deleted -> cancel immediately
   if(Strategy == STRAT_TRENDLINE_LIMIT)
   {
      RefreshTrendlineNameFromInputs();
      if(!TrendlineShouldBeActive())
      {
         CancelExactTrendlineLifecyclePending("OnTick inactive");
         return;
      }

       MaintainTrendlineLifecycle("OnTick");
       return;
   }

   if(Strategy == STRAT_STANDARD_LIMIT)
   {
      if(!StandardLimitShouldBeActive())
      {
         Print(EA_COMMENT, ": Standard limit strategy inactive/invalid. Cancelling pending orders.");
         CancelAllPendingByMagic();
         return;
      }
      MaintainStandardLimit("OnTick");
      return;
   }

   // Standard manual market execution is deliberately OnInit-only. Reinitialization
   // is guarded by the persistent terminal-global token; ticks never submit it.
   if(Strategy == STRAT_STANDARD_MARKET) return;

   // EMA bounce strategy
   if(Strategy == STRAT_EMA_BOUNCE)
   {
      if(InPosition()) return;
      if(!IsNewBar()) return;
      if(OrdersEnabled) PlaceMarketEmaBounce();
   }
}

void OnTimer()
{
   PublishDesktopAccount();
   PublishDesktopLifecycle();
   MaybeExportPepperstoneSpreads();
   if(UsePriceDistanceInputs && !UseDesktopTraderControls) return;

   if(UseDesktopTraderControls)
   {
      RefreshDesktopReconciliation();
      if(!UsePriceDistanceInputs || g_portablePresetActionActivated)
         MaintainDesktopTrendlineLifecycle("OnTimer desktop maintenance");
      int generationHandle=INVALID_HANDLE;
      int planHandle=ReadOfferedPlan(generationHandle);
      WriteDesktopTraderStatus();
      if(!UsePriceDistanceInputs || OrdersEnabled)
         HandleDesktopTraderCommand();
      if(planHandle!=INVALID_HANDLE) FileClose(planHandle);
      if(generationHandle!=INVALID_HANDLE) FileClose(generationHandle);
      if(UsePriceDistanceInputs && OrdersEnabled && g_portablePresetActionActivated)
         MaintainDesktopTrendlineLifecycle("OnTimer portable command maintenance");
      WriteDesktopTraderStatus();
      return;
   }

   if(UsePriceDistanceInputs) return;

   // Mirrors OnTick gating so cancel happens even with no ticks
   if(Strategy == STRAT_STANDARD_LIMIT)
   {
      if(!OrdersEnabled || !StandardLimitShouldBeActive())
      {
         CancelAllPendingByMagic();
         return;
      }
      MaintainStandardLimit("OnTimer");
      return;
   }

   // The one-shot market strategy is never driven by the timer.
   if(Strategy == STRAT_STANDARD_MARKET) return;

   if(Strategy != STRAT_TRENDLINE_LIMIT) return;

   RefreshTrendlineNameFromInputs();

   if(!TrendlineShouldBeActive())
   {
      CancelExactTrendlineLifecyclePending("OnTimer inactive");
      return;
   }

    MaintainTrendlineLifecycle("OnTimer");
}
