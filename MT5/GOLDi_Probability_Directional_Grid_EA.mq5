//+------------------------------------------------------------------+
//| GOLDi_Probability_Grid_EA.mq5                                    |
//| One-direction grid selected by a weighted market-condition score |
//| Strategy Tester only. Intended for XM GOLD.i#.                   |
//+------------------------------------------------------------------+
#property strict
#property version   "1.00"
#property description "Probability-score directional grid; no martingale; risk-capped."

#include <Trade/Trade.mqh>
CTrade trade;

input double InpLot                    = 0.01;
input int    InpLevels                 = 2;
input int    InpGridSpacingPoints      = 300;
input double InpMinDirectionScore      = 65.0;
input double InpMinScoreDifference     = 15.0;
input ENUM_TIMEFRAMES InpBiasTF        = PERIOD_H1;
input ENUM_TIMEFRAMES InpConfirmTF     = PERIOD_M15;
input int    InpEMAPeriod              = 233;
input int    InpADXPeriod              = 14;
input double InpADXMinimum             = 18.0;
input int    InpRSIPeriod              = 14;
input int    InpATRPeriod              = 14;
input double InpBasketTarget           = 5.00;
input double InpBasketLoss             = 5.00;
input double InpDailyLossLimit         = 10.00;
input double InpMaxEquityDDPercent     = 0.5;
input double InpMaxTotalLots           = 0.02;
input int    InpMaxSpreadPoints        = 100;
input int    InpPauseAfterLossMinutes  = 60;
input ulong  InpMagic                  = 14122027;
input int    InpDeviationPoints        = 50;

int hEmaH1=INVALID_HANDLE, hEmaM15=INVALID_HANDLE;
int hAdx=INVALID_HANDLE, hRsi=INVALID_HANDLE, hAtr=INVALID_HANDLE;
datetime cycleStart=0, pauseUntil=0;
double cycleStartEquity=0.0;
int activeDirection=0; // +1 buy grid, -1 sell grid
bool closingCycle=false, pauseAfterClose=false, dailyStop=false;

bool IsOurPosition()
{
   return PositionGetString(POSITION_SYMBOL)==_Symbol &&
          (ulong)PositionGetInteger(POSITION_MAGIC)==InpMagic;
}
bool IsOurOrder()
{
   return OrderGetString(ORDER_SYMBOL)==_Symbol &&
          (ulong)OrderGetInteger(ORDER_MAGIC)==InpMagic;
}
int PositionCount()
{
   int n=0;
   for(int i=PositionsTotal()-1;i>=0;i--)
      if(PositionGetTicket(i)>0 && IsOurPosition()) n++;
   return n;
}
int PendingCount()
{
   int n=0;
   for(int i=OrdersTotal()-1;i>=0;i--)
      if(OrderGetTicket(i)>0 && IsOurOrder()) n++;
   return n;
}

bool ReadOne(int handle,int buffer,int shift,double &value)
{
   double a[1];
   if(handle==INVALID_HANDLE || CopyBuffer(handle,buffer,shift,1,a)!=1) return false;
   value=a[0];
   return MathIsValidNumber(value);
}

// Weighted directional score: H1 trend 30, M15 confirmation 25,
// ADX strength 20, RSI momentum 15, ATR regime 10.
// This is a heuristic score, NOT a statistically calibrated probability.
bool GetScores(double &bull,double &bear,double &atrPoints)
{
   double e1,e15,adx,rsi,atr;
   MqlRates r1[1],r15[1];
   if(!ReadOne(hEmaH1,0,1,e1) || !ReadOne(hEmaM15,0,1,e15) ||
      !ReadOne(hAdx,0,1,adx) || !ReadOne(hRsi,0,1,rsi) ||
      !ReadOne(hAtr,0,1,atr)) return false;
   if(CopyRates(_Symbol,InpBiasTF,1,1,r1)!=1 ||
      CopyRates(_Symbol,InpConfirmTF,1,1,r15)!=1) return false;

   bull=0.0; bear=0.0;
   if(r1[0].close>e1) bull+=30.0; else if(r1[0].close<e1) bear+=30.0;
   if(r15[0].close>e15) bull+=25.0; else if(r15[0].close<e15) bear+=25.0;
   if(adx>=InpADXMinimum)
   {
      if(r1[0].close>e1) bull+=20.0;
      else if(r1[0].close<e1) bear+=20.0;
   }
   if(rsi>=55.0) bull+=15.0;
   else if(rsi<=45.0) bear+=15.0;
   atrPoints=atr/_Point;
   // ATR must be non-trivial, but avoid treating extreme volatility as a directional signal.
   if(atrPoints>=InpGridSpacingPoints*0.5 &&
      atrPoints<=InpGridSpacingPoints*8.0)
   {
      if(bull>bear) bull+=10.0;
      else if(bear>bull) bear+=10.0;
   }
   return true;
}

int GetDirection(double &bull,double &bear)
{
   double atrPoints=0;
   if(!GetScores(bull,bear,atrPoints)) return 0;
   if(bull>=InpMinDirectionScore && bull-bear>=InpMinScoreDifference) return 1;
   if(bear>=InpMinDirectionScore && bear-bull>=InpMinScoreDifference) return -1;
   return 0;
}

double BasketNet()
{
   double net=0.0;
   if(cycleStart>0 && HistorySelect(cycleStart,TimeCurrent()))
   {
      for(int i=0;i<HistoryDealsTotal();i++)
      {
         ulong d=HistoryDealGetTicket(i);
         if(d==0 || HistoryDealGetString(d,DEAL_SYMBOL)!=_Symbol ||
            (ulong)HistoryDealGetInteger(d,DEAL_MAGIC)!=InpMagic) continue;
         net+=HistoryDealGetDouble(d,DEAL_PROFIT)+HistoryDealGetDouble(d,DEAL_SWAP)
             +HistoryDealGetDouble(d,DEAL_COMMISSION);
      }
   }
   for(int i=PositionsTotal()-1;i>=0;i--)
      if(PositionGetTicket(i)>0 && IsOurPosition())
         net+=PositionGetDouble(POSITION_PROFIT)+PositionGetDouble(POSITION_SWAP);
   return net;
}

double DailyNet()
{
   datetime from=StringToTime(TimeToString(TimeCurrent(),TIME_DATE));
   double net=0.0;
   if(HistorySelect(from,TimeCurrent()))
      for(int i=0;i<HistoryDealsTotal();i++)
      {
         ulong d=HistoryDealGetTicket(i);
         if(d==0 || HistoryDealGetString(d,DEAL_SYMBOL)!=_Symbol ||
            (ulong)HistoryDealGetInteger(d,DEAL_MAGIC)!=InpMagic) continue;
         net+=HistoryDealGetDouble(d,DEAL_PROFIT)+HistoryDealGetDouble(d,DEAL_SWAP)
             +HistoryDealGetDouble(d,DEAL_COMMISSION);
      }
   for(int i=PositionsTotal()-1;i>=0;i--)
      if(PositionGetTicket(i)>0 && IsOurPosition())
         net+=PositionGetDouble(POSITION_PROFIT)+PositionGetDouble(POSITION_SWAP);
   return net;
}

void DeletePending()
{
   trade.SetExpertMagicNumber(InpMagic);
   for(int i=OrdersTotal()-1;i>=0;i--)
   {
      ulong t=OrderGetTicket(i);
      if(t>0 && IsOurOrder() && !trade.OrderDelete(t))
         Print("Pending delete failed #",t,": ",trade.ResultRetcodeDescription());
   }
}
void CloseAllPositions()
{
   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpDeviationPoints);
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong t=PositionGetTicket(i);
      if(t>0 && IsOurPosition() && !trade.PositionClose(t))
         Print("Position close failed #",t,": ",trade.ResultRetcodeDescription());
   }
}
void BeginClose(bool pause,bool dayStop)
{
   closingCycle=true;
   pauseAfterClose=pause;
   dailyStop=dayStop;
   DeletePending();
   CloseAllPositions();
}

bool SpreadOK()
{
   double a=SymbolInfoDouble(_Symbol,SYMBOL_ASK), b=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   return a>0 && b>0 && (InpMaxSpreadPoints<=0 || (a-b)/_Point<=InpMaxSpreadPoints);
}

bool PlaceDirectionalGrid(int direction)
{
   if(direction==0 || !SpreadOK()) return false;
   double vmin=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN);
   double vmax=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX);
   double step=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP);
   if(step<=0 || InpLot<vmin || InpLot*InpLevels>InpMaxTotalLots+1e-8) return false;
   double lot=MathMin(InpLot,vmax);
   lot=MathFloor(lot/step+1e-8)*step;
   int vd=2;
   if(step<0.01) vd=3;
   if(step<0.001) vd=4;
   lot=NormalizeDouble(lot,vd);
   int stop=(int)SymbolInfoInteger(_Symbol,SYMBOL_TRADE_STOPS_LEVEL);
   double dist=MathMax((double)InpGridSpacingPoints,(double)stop+2)*_Point;
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK), bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpDeviationPoints);
   trade.SetTypeFillingBySymbol(_Symbol);
   bool ok=true;
   for(int level=1;level<=InpLevels;level++)
   {
      double price=(direction>0 ? ask+dist*level : bid-dist*level);
      price=NormalizeDouble(price,_Digits);
      bool sent=(direction>0)
         ? trade.BuyStop(lot,price,_Symbol,0,0,ORDER_TIME_GTC,0,"ProbGrid BUY")
         : trade.SellStop(lot,price,_Symbol,0,0,ORDER_TIME_GTC,0,"ProbGrid SELL");
      if(!sent)
      {
         Print("Grid order rejected: ",trade.ResultRetcode()," ",trade.ResultRetcodeDescription());
         ok=false;
      }
   }
   return ok;
}

void Manage()
{
   if(closingCycle)
   {
      if(PositionCount()==0 && PendingCount()==0)
      {
         closingCycle=false;
         activeDirection=0;
         if(dailyStop)
         {
            pauseUntil=StringToTime(TimeToString(TimeCurrent(),TIME_DATE))+86400;
         }
         else if(pauseAfterClose && InpPauseAfterLossMinutes>0)
            pauseUntil=TimeCurrent()+InpPauseAfterLossMinutes*60;
         pauseAfterClose=false;
         dailyStop=false;
         cycleStart=TimeCurrent();
         cycleStartEquity=AccountInfoDouble(ACCOUNT_EQUITY);
      }
      return;
   }

   double basket=BasketNet();
   double daily=DailyNet();
   double dd=(cycleStartEquity>0 ?
      (cycleStartEquity-AccountInfoDouble(ACCOUNT_EQUITY))/cycleStartEquity*100.0 : 0);
   if((InpBasketTarget>0 && basket>=InpBasketTarget) ||
      (InpBasketLoss>0 && basket<=-InpBasketLoss) ||
      (InpMaxEquityDDPercent>0 && dd>=InpMaxEquityDDPercent) ||
      (InpDailyLossLimit>0 && daily<=-InpDailyLossLimit))
   {
      bool day=(InpDailyLossLimit>0 && daily<=-InpDailyLossLimit);
      bool loss=(basket<=-InpBasketLoss || dd>=InpMaxEquityDDPercent || day);
      BeginClose(loss,day);
      return;
   }
   if(TimeCurrent()<pauseUntil) return;

   double bull=0,bear=0;
   int dir=GetDirection(bull,bear);
   if(dir==0) return; // No sufficiently strong edge: do not seed new trades.

   if(activeDirection==0 && PositionCount()==0 && PendingCount()==0)
   {
      cycleStart=TimeCurrent();
      cycleStartEquity=AccountInfoDouble(ACCOUNT_EQUITY);
      activeDirection=dir;
      PlaceDirectionalGrid(dir);
      Print("Probability score selected ",dir>0?"BUY":"SELL",
            " grid. Bull score=",DoubleToString(bull,1),
            " Bear score=",DoubleToString(bear,1));
      return;
   }

   if(activeDirection!=0 && dir!=activeDirection)
   {
      // On confirmed direction change: close losing positions against new signal,
      // keep profitable positions, delete stale pending orders, then seed new side.
      trade.SetExpertMagicNumber(InpMagic);
      for(int i=PositionsTotal()-1;i>=0;i--)
      {
         ulong t=PositionGetTicket(i);
         if(t==0 || !IsOurPosition()) continue;
         ENUM_POSITION_TYPE typ=(ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
         double p=PositionGetDouble(POSITION_PROFIT)+PositionGetDouble(POSITION_SWAP);
         bool against=((dir>0 && typ==POSITION_TYPE_SELL) || (dir<0 && typ==POSITION_TYPE_BUY));
         if(against && p<0 && !trade.PositionClose(t))
            Print("Counter-signal position close failed #",t,": ",trade.ResultRetcodeDescription());
      }
      DeletePending();
      activeDirection=dir;
      if(PendingCount()==0) PlaceDirectionalGrid(dir);
      Print("Signal flipped. New one-direction grid: ",dir>0?"BUY":"SELL",
            ". Bull=",DoubleToString(bull,1)," Bear=",DoubleToString(bear,1));
   }
}

int OnInit()
{
   if(!MQLInfoInteger(MQL_TESTER))
   {
      Print("Strategy Tester only. Live/demo chart execution is disabled.");
      return INIT_FAILED;
   }
   if(InpLot<=0 || InpLevels<1 || InpGridSpacingPoints<1 ||
      InpMinDirectionScore<0 || InpMinDirectionScore>100 ||
      InpMinScoreDifference<0 || InpMaxTotalLots<0 ||
      InpBasketTarget<=0 || InpPauseAfterLossMinutes<0) return INIT_PARAMETERS_INCORRECT;

   hEmaH1=iMA(_Symbol,InpBiasTF,InpEMAPeriod,0,MODE_EMA,PRICE_CLOSE);
   hEmaM15=iMA(_Symbol,InpConfirmTF,InpEMAPeriod,0,MODE_EMA,PRICE_CLOSE);
   hAdx=iADX(_Symbol,InpBiasTF,InpADXPeriod);
   hRsi=iRSI(_Symbol,InpConfirmTF,InpRSIPeriod,PRICE_CLOSE);
   hAtr=iATR(_Symbol,InpConfirmTF,InpATRPeriod);
   if(hEmaH1==INVALID_HANDLE || hEmaM15==INVALID_HANDLE || hAdx==INVALID_HANDLE ||
      hRsi==INVALID_HANDLE || hAtr==INVALID_HANDLE) return INIT_FAILED;

   cycleStart=TimeCurrent();
   cycleStartEquity=AccountInfoDouble(ACCOUNT_EQUITY);
   Print("Probability Grid EA initialized. Scores are heuristic, not calibrated probabilities.");
   return INIT_SUCCEEDED;
}
void OnDeinit(const int reason)
{
   if(hEmaH1!=INVALID_HANDLE) IndicatorRelease(hEmaH1);
   if(hEmaM15!=INVALID_HANDLE) IndicatorRelease(hEmaM15);
   if(hAdx!=INVALID_HANDLE) IndicatorRelease(hAdx);
   if(hRsi!=INVALID_HANDLE) IndicatorRelease(hRsi);
   if(hAtr!=INVALID_HANDLE) IndicatorRelease(hAtr);
}
void OnTick()
{
   if(MQLInfoInteger(MQL_TESTER)) Manage();
}
//+------------------------------------------------------------------+
