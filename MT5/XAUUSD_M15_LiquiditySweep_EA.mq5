//+------------------------------------------------------------------+
//| XAUUSD_M15_LiquiditySweep_EA.mq5                                  |
//| Strategy Tester only. No live/demo trading outside tester.       |
//| M15 sweep -> MSS + FVG -> midpoint retest; closed H1 EMA233 bias.  |
//+------------------------------------------------------------------+
#property strict
#property version   "1.00"
#property description "Tester-only XAUUSD M15 liquidity sweep/MSS/FVG retest EA"

#include <Trade/Trade.mqh>
CTrade trade;

input double InpRiskPercent       = 0.50;   // Risk per trade (% balance)
input double InpRewardRisk        = 3.00;   // Take profit in R
input int    InpPivotLookback     = 50;     // Search recent confirmed swing pivots
input int    InpMSSWindow         = 12;     // Bars allowed after sweep for MSS/FVG
input int    InpMaxHoldBars       = 160;    // Cancel pending / time exit after M15 bars
input int    InpEMAPeriod         = 233;    // H1 EMA period
input ulong  InpMagic             = 13122028;
input int    InpDeviationPoints   = 50;

input int    InpMaxSpreadPoints      = 80;     // Maximum allowed spread in points
input bool   InpUseSessionFilter     = true;   // Session hours use broker server time
input int    InpSessionStartHour     = 7;      // Start hour (server time)
input int    InpSessionEndHour       = 20;     // End hour (server time, exclusive)
input double InpMaxDailyLossPct      = 2.00;   // Stop after this realized daily loss
input int    InpMaxTradesPerDay      = 4;      // Maximum entries per server day
input int    InpMaxConsecutiveLosses = 3;     // Pause after consecutive losing exits
input double InpBreakEvenAtR         = 1.00;   // Move SL to entry at 1R
input double InpTrailStartAtR        = 1.50;   // Start trailing at 1.5R
input double InpTrailDistanceR       = 1.00;   // Trail distance in initial R
input string InpNewsTimes            = "";     // Manual news times: YYYY.MM.DD HH:MI;...
input int    InpNewsBlockMinutes     = 30;     // Block +/- minutes around each listed event

int emaHandle = INVALID_HANDLE;
datetime lastM15Bar = 0;
datetime setupTime = 0;
int pendingAge = 0;
bool setupActive = false;
bool setupLong = false;
double setupEntry = 0.0, setupSL = 0.0, setupTP = 0.0;
ulong pendingTicket = 0;

bool IsNewM15Bar()
{
   datetime t = iTime(_Symbol, PERIOD_M15, 0);
   if(t == 0 || t == lastM15Bar) return false;
   lastM15Bar = t;
   return true;
}

double NormalizePrice(double p)
{
   return NormalizeDouble(p, (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS));
}

double LotsForRisk(double entry, double sl)
{
   double riskMoney = AccountInfoDouble(ACCOUNT_BALANCE) * InpRiskPercent / 100.0;
   double tickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double tickValue = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double distance = MathAbs(entry - sl);
   if(distance <= 0 || tickSize <= 0 || tickValue <= 0) return 0.0;
   double lossPerLot = (distance / tickSize) * tickValue;
   if(lossPerLot <= 0) return 0.0;
   double lots = riskMoney / lossPerLot;
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(step <= 0) return 0.0;
   lots = MathFloor(lots / step) * step;
   if(lots < vmin) return 0.0; // Do not round up above configured risk.
   lots = MathMin(vmax, lots);
   return NormalizeDouble(lots, 2);
}

bool HasOurPosition()
{
   for(int i=PositionsTotal()-1; i>=0; --i)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket > 0 && PositionGetString(POSITION_SYMBOL) == _Symbol &&
         (ulong)PositionGetInteger(POSITION_MAGIC) == InpMagic)
         return true;
   }
   return false;
}

bool HasOurPending()
{
   for(int i=OrdersTotal()-1; i>=0; --i)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket > 0 && OrderGetString(ORDER_SYMBOL) == _Symbol &&
         (ulong)OrderGetInteger(ORDER_MAGIC) == InpMagic)
      {
         pendingTicket = ticket;
         return true;
      }
   }
   pendingTicket = 0;
   return false;
}

void CancelOurPending()
{
   if(HasOurPending())
      trade.OrderDelete(pendingTicket);
   pendingTicket = 0;
   setupActive = false;
   pendingAge = 0;
}

bool GetClosedH1EMA(double &ema)
{
   double buf[];
   ArraySetAsSeries(buf, true);
   // Shift 1 = last fully closed H1 candle, never use the forming candle.
   if(CopyBuffer(emaHandle, 0, 1, 1, buf) != 1) return false;
   ema = buf[0];
   return (ema != EMPTY_VALUE && ema > 0);
}

bool IsSwingHigh(int shift)
{
   double x = iHigh(_Symbol, PERIOD_M15, shift);
   if(x <= 0) return false;
   return x > iHigh(_Symbol, PERIOD_M15, shift+1) &&
          x > iHigh(_Symbol, PERIOD_M15, shift+2) &&
          x >= iHigh(_Symbol, PERIOD_M15, shift-1) &&
          x >= iHigh(_Symbol, PERIOD_M15, shift-2);
}

bool IsSwingLow(int shift)
{
   double x = iLow(_Symbol, PERIOD_M15, shift);
   if(x <= 0) return false;
   return x < iLow(_Symbol, PERIOD_M15, shift+1) &&
          x < iLow(_Symbol, PERIOD_M15, shift+2) &&
          x <= iLow(_Symbol, PERIOD_M15, shift-1) &&
          x <= iLow(_Symbol, PERIOD_M15, shift-2);
}

bool FindRecentPivots(int sweepShift, int &sh, double &swingHigh,
                      int &sl, double &swingLow)
{
   sh = -1; sl = -1;
   // Search from the nearest eligible confirmed pivot backwards.
   for(int k=sweepShift+3; k<=sweepShift+InpPivotLookback; ++k)
   {
      if(sh < 0 && IsSwingHigh(k)) { sh=k; swingHigh=iHigh(_Symbol,PERIOD_M15,k); }
      if(sl < 0 && IsSwingLow(k))  { sl=k; swingLow=iLow(_Symbol,PERIOD_M15,k); }
      if(sh >= 0 && sl >= 0) return true;
   }
   return false;
}

void DetectNewSetup()
{
   if(HasOurPosition() || HasOurPending() || setupActive) return;

   // At each new M15 bar, inspect recent sweep candles (shift 2..MSSWindow+1).
   // In MT5 series indexing, smaller shifts are newer candles.
   for(int sweep=2; sweep<=InpMSSWindow+1; ++sweep)
   {
      int sh, sl;
      double swingHigh=0, swingLow=0;
      if(!FindRecentPivots(sweep, sh, swingHigh, sl, swingLow)) continue;

      double sweepHigh=iHigh(_Symbol,PERIOD_M15,sweep);
      double sweepLow=iLow(_Symbol,PERIOD_M15,sweep);
      bool longSweep = (sweepLow < swingLow);
      bool shortSweep = (sweepHigh > swingHigh);
      if(!longSweep && !shortSweep) continue;

      // Search bars after the sweep in chronological order: nearest after-sweep
      // bar first (sweep-1), progressing toward the latest closed bar (shift 1).
      int oldestAllowed=MathMax(1,sweep-InpMSSWindow);
      for(int q=sweep-1; q>=oldestAllowed; --q)
      {
         double o=iOpen(_Symbol,PERIOD_M15,q);
         double cl=iClose(_Symbol,PERIOD_M15,q);
         double h=iHigh(_Symbol,PERIOD_M15,q);
         double l=iLow(_Symbol,PERIOD_M15,q);
         double h2=iHigh(_Symbol,PERIOD_M15,q+2);
         double l2=iLow(_Symbol,PERIOD_M15,q+2);

         if(longSweep && cl > swingHigh && cl > o && l > h2)
         {
            setupLong=true;
            setupSL=NormalizePrice(sweepLow);
            double fvgBottom=h2, fvgTop=l;
            setupEntry=NormalizePrice((fvgBottom+fvgTop)/2.0);
            if(setupEntry <= setupSL) return;
            setupTP=NormalizePrice(setupEntry + InpRewardRisk*(setupEntry-setupSL));
            setupTime=iTime(_Symbol,PERIOD_M15,q);
            setupActive=true;
            pendingAge=0;
            return;
         }
         if(shortSweep && cl < swingLow && cl < o && h < l2)
         {
            setupLong=false;
            setupSL=NormalizePrice(sweepHigh);
            double fvgTop=l2, fvgBottom=h;
            setupEntry=NormalizePrice((fvgBottom+fvgTop)/2.0);
            if(setupEntry >= setupSL) return;
            setupTP=NormalizePrice(setupEntry - InpRewardRisk*(setupSL-setupEntry));
            setupTime=iTime(_Symbol,PERIOD_M15,q);
            setupActive=true;
            pendingAge=0;
            return;
         }

         // A later candle taking the swept extreme invalidates the setup.
         if(longSweep && l < swingLow) longSweep=false;
         if(shortSweep && h > swingHigh) shortSweep=false;
         if(!longSweep && !shortSweep) break;
      }
   }
}
void ManageSetup()
{
   if(!setupActive) return;
   if(!RiskGuardsAllowNewOrder() && !HasOurPending()) return;
   if(HasOurPosition()) { setupActive=false; return; }
   if(HasOurPending())
   {
      if(!IsSessionAllowed() || IsManualNewsBlocked()) { CancelOurPending(); return; }
      int nEntries,nStreak; double nNet; GetTodayStats(nEntries,nNet,nStreak);
      if((InpMaxDailyLossPct>0 && nNet<=-AccountInfoDouble(ACCOUNT_BALANCE)*InpMaxDailyLossPct/100.0) || (InpMaxTradesPerDay>0 && nEntries>=InpMaxTradesPerDay) || (InpMaxConsecutiveLosses>0 && nStreak>=InpMaxConsecutiveLosses)) { CancelOurPending(); return; }
      pendingAge++;
      // Cancel if price breaches sweep wick before the limit entry.
      double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
      double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
      if((setupLong && bid <= setupSL) || (!setupLong && ask >= setupSL) ||
         pendingAge >= InpMaxHoldBars)
         CancelOurPending();
      return;
   }

   double ema;
   if(!GetClosedH1EMA(ema)) return;
   double m30Close=iClose(_Symbol,PERIOD_M15,1);
   // Keep waiting while the closed-M15 candle is on the wrong side of the last completed H1 EMA.
   if(setupLong && m30Close <= ema) return;
   if(!setupLong && m30Close >= ema) return;
   int setupShift=iBarShift(_Symbol,PERIOD_M15,setupTime,false);
   if(setupShift < 0 || setupShift >= InpMaxHoldBars) { setupActive=false; return; }

   double lots=LotsForRisk(setupEntry,setupSL);
   if(lots <= 0) { setupActive=false; return; }
   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpDeviationPoints);
   trade.SetTypeFillingBySymbol(_Symbol);

   bool ok=false;
   datetime expiry=TimeCurrent() + (datetime)(InpMaxHoldBars*PeriodSeconds(PERIOD_M15));
   if(setupLong)
      ok=trade.BuyLimit(lots,setupEntry,_Symbol,setupSL,setupTP,ORDER_TIME_SPECIFIED,expiry,"M15 Sweep MSS FVG L");
   else
      ok=trade.SellLimit(lots,setupEntry,_Symbol,setupSL,setupTP,ORDER_TIME_SPECIFIED,expiry,"M15 Sweep MSS FVG S");

   if(!ok)
      Print("Pending order rejected: ",trade.ResultRetcode()," ",trade.ResultRetcodeDescription());
   else
      pendingTicket=trade.ResultOrder();
}


datetime ServerDayStart()
{
   return StringToTime(TimeToString(TimeCurrent(),TIME_DATE));
}
void GetTodayStats(int &entries,double &realizedNet,int &lossStreak)
{
   entries=0; realizedNet=0.0; lossStreak=0;
   if(!HistorySelect(ServerDayStart(),TimeCurrent())) return;
   int total=HistoryDealsTotal();
   for(int i=0;i<total;i++)
   {
      ulong deal=HistoryDealGetTicket(i);
      if(deal==0 || HistoryDealGetString(deal,DEAL_SYMBOL)!=_Symbol ||
         (ulong)HistoryDealGetInteger(deal,DEAL_MAGIC)!=InpMagic) continue;
      ENUM_DEAL_ENTRY e=(ENUM_DEAL_ENTRY)HistoryDealGetInteger(deal,DEAL_ENTRY);
      if(e==DEAL_ENTRY_IN) entries++;
      if(e==DEAL_ENTRY_OUT || e==DEAL_ENTRY_OUT_BY || e==DEAL_ENTRY_INOUT)
         realizedNet+=HistoryDealGetDouble(deal,DEAL_PROFIT)+HistoryDealGetDouble(deal,DEAL_SWAP)+HistoryDealGetDouble(deal,DEAL_COMMISSION);
   }
   for(int i=total-1;i>=0;i--)
   {
      ulong deal=HistoryDealGetTicket(i);
      if(deal==0 || HistoryDealGetString(deal,DEAL_SYMBOL)!=_Symbol ||
         (ulong)HistoryDealGetInteger(deal,DEAL_MAGIC)!=InpMagic) continue;
      ENUM_DEAL_ENTRY e=(ENUM_DEAL_ENTRY)HistoryDealGetInteger(deal,DEAL_ENTRY);
      if(e!=DEAL_ENTRY_OUT && e!=DEAL_ENTRY_OUT_BY && e!=DEAL_ENTRY_INOUT) continue;
      double net=HistoryDealGetDouble(deal,DEAL_PROFIT)+HistoryDealGetDouble(deal,DEAL_SWAP)+HistoryDealGetDouble(deal,DEAL_COMMISSION);
      if(net<0) lossStreak++; else if(net>0) break;
   }
}
bool IsSessionAllowed()
{
   if(!InpUseSessionFilter) return true;
   MqlDateTime now; TimeToStruct(TimeCurrent(),now);
   if(InpSessionStartHour==InpSessionEndHour) return true;
   if(InpSessionStartHour<InpSessionEndHour) return now.hour>=InpSessionStartHour && now.hour<InpSessionEndHour;
   return now.hour>=InpSessionStartHour || now.hour<InpSessionEndHour;
}
bool IsManualNewsBlocked()
{
   if(StringLen(InpNewsTimes)==0) return false;
   string items[]; int n=StringSplit(InpNewsTimes,StringGetCharacter(";",0),items);
   datetime now=TimeCurrent();
   for(int i=0;i<n;i++)
   {
      string stamp=items[i]; StringTrimLeft(stamp); StringTrimRight(stamp);
      if(StringLen(stamp)<16) continue;
      datetime eventTime=StringToTime(stamp);
      if(eventTime>0 && MathAbs((double)(now-eventTime))<=InpNewsBlockMinutes*60) return true;
   }
   return false;
}
bool RiskGuardsAllowNewOrder()
{
   int entries,streak; double net; GetTodayStats(entries,net,streak);
   double maxLoss=AccountInfoDouble(ACCOUNT_BALANCE)*InpMaxDailyLossPct/100.0;
   if(InpMaxDailyLossPct>0 && net<=-maxLoss) return false;
   if(InpMaxTradesPerDay>0 && entries>=InpMaxTradesPerDay) return false;
   if(InpMaxConsecutiveLosses>0 && streak>=InpMaxConsecutiveLosses) return false;
   if(!IsSessionAllowed() || IsManualNewsBlocked()) return false;
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK),bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   if(_Point<=0 || ask<=0 || bid<=0) return false;
   if(InpMaxSpreadPoints>0 && (ask-bid)/_Point>InpMaxSpreadPoints) return false;
   return true;
}
void ManageBreakEvenAndTrailing()
{
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0 || PositionGetString(POSITION_SYMBOL)!=_Symbol ||
         (ulong)PositionGetInteger(POSITION_MAGIC)!=InpMagic) continue;
      long type=PositionGetInteger(POSITION_TYPE);
      double open=PositionGetDouble(POSITION_PRICE_OPEN),sl=PositionGetDouble(POSITION_SL),tp=PositionGetDouble(POSITION_TP);
      if(open<=0 || tp<=0 || InpRewardRisk<=0) continue;
      double initialR=MathAbs(tp-open)/InpRewardRisk;
      if(initialR<=0) continue;
      double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID),ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
      bool isBuy=(type==POSITION_TYPE_BUY);
      double current=isBuy?bid:ask;
      double rNow=(isBuy?(current-open):(open-current))/initialR;
      double desiredSL=sl;
      if(rNow>=InpBreakEvenAtR)
      {
         if(isBuy && (sl==0 || sl<open)) desiredSL=open;
         if(!isBuy && (sl==0 || sl>open)) desiredSL=open;
      }
      if(rNow>=InpTrailStartAtR && InpTrailDistanceR>0)
      {
         double trail=isBuy?(current-InpTrailDistanceR*initialR):(current+InpTrailDistanceR*initialR);
         if(isBuy && trail>desiredSL) desiredSL=trail;
         if(!isBuy && (desiredSL==0 || trail<desiredSL)) desiredSL=trail;
      }
      desiredSL=NormalizePrice(desiredSL);
      if(desiredSL<=0 || desiredSL==sl) continue;
      double minDist=(double)SymbolInfoInteger(_Symbol,SYMBOL_TRADE_STOPS_LEVEL)*_Point;
      if(isBuy && desiredSL>=bid-minDist) continue;
      if(!isBuy && desiredSL<=ask+minDist) continue;
      trade.SetExpertMagicNumber(InpMagic);
      trade.PositionModify(ticket,desiredSL,tp);
   }
}

int OnInit()
{
   if(!MQLInfoInteger(MQL_TESTER))
   {
      Print("This EA is restricted to Strategy Tester. It will not trade on a live/demo chart.");
      return INIT_FAILED;
   }
   if(_Period != PERIOD_M15)
   {
      Print("Please run this EA on M15 timeframe.");
      return INIT_PARAMETERS_INCORRECT;
   }
   emaHandle=iMA(_Symbol,PERIOD_H1,InpEMAPeriod,0,MODE_EMA,PRICE_CLOSE);
   if(emaHandle==INVALID_HANDLE) return INIT_FAILED;
   trade.SetExpertMagicNumber(InpMagic);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(emaHandle!=INVALID_HANDLE) IndicatorRelease(emaHandle);
}

void ManageOpenPositionTimeExit()
{
   for(int i=PositionsTotal()-1; i>=0; --i)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0) continue;
      if(PositionGetString(POSITION_SYMBOL)!=_Symbol || (ulong)PositionGetInteger(POSITION_MAGIC)!=InpMagic) continue;
      datetime opened=(datetime)PositionGetInteger(POSITION_TIME);
      int barsHeld=iBarShift(_Symbol,PERIOD_M15,opened,false);
      if(barsHeld>=InpMaxHoldBars)
      {
         trade.SetExpertMagicNumber(InpMagic);
         trade.PositionClose(_Symbol);
      }
   }
}

void OnTick()
{
   if(!MQLInfoInteger(MQL_TESTER)) return;
   ManageBreakEvenAndTrailing();
   if(!IsNewM15Bar()) return;
   ManageOpenPositionTimeExit();
   DetectNewSetup();
   ManageSetup();
}
