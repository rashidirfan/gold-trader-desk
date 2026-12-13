//+------------------------------------------------------------------+
//| GOLDi_Dual_Grid_Basket_EA.mq5                                    |
//| Fixed-distance dual-sided pending grid with basket close/reseed. |
//| Strategy Tester only. Designed for XM symbol GOLD.i#; capped fixed-lot risk controls.            |
//+------------------------------------------------------------------+
#property strict
#property version   "1.40"
#property description "Dual-sided fixed-lot grid; capped exposure; basket and daily loss controls."

#include <Trade/Trade.mqh>
CTrade trade;

input double InpBaseLot              = 0.01;    // First grid level lot
input double InpLotMultiplier        = 1.00;    // Fixed lot progression for lower exposure    // Lot progression per level (e.g. 1.5)
input int    InpGridLevelsPerSide    = 2;       // Fewer levels per side       // Buy Stop levels AND Sell Stop levels
input int    InpGridSpacingPoints    = 300;     // Fixed distance between levels, in symbol points
input double InpBasketProfitTarget   = 5.00;   // Close entire cycle at this net profit (account currency)
input double InpMaxBasketLoss        = 5.00;   // Emergency close at this net loss; 0 disables
input double InpMaxEquityDDPercent   = 0.5;    // Tester equity drawdown stop from cycle start; 0 disables
input int    InpMaxSpreadPoints      = 100;     // Maximum spread to seed a new grid; 0 disables
input double InpMaxTotalLots         = 0.04;    // Maximum planned lots across both grid sides
input int    InpPauseAfterLossMinutes = 60;
input double InpDailyLossLimit        = 10.00;    // Stop new cycles for the day after this net daily loss      // Pause after basket loss / equity stop
input ulong  InpMagic                = 14122026;
input int    InpDeviationPoints      = 50;
input bool   InpUseM3Chart           = true;    // Require M3 chart in Strategy Tester
input ENUM_TIMEFRAMES InpBiasTimeframe = PERIOD_H1; // Higher-timeframe market bias
input int    InpBiasEMAPeriod         = 233;         // EMA period for bias
input bool   InpCloseLosingCounterBias = true;       // Close losing positions against confirmed bias

datetime cycleStart = 0;
double cycleStartEquity = 0.0;
bool closingCycle = false;
datetime pauseUntil = 0;
bool pauseAfterClose = false;
bool dailyStopTriggered = false;
int biasEmaHandle = INVALID_HANDLE;
int lastConfirmedBias = 0;
bool gridRefreshInProgress = false;

string CycleStartKey()
{
   return "DG_START_" + _Symbol + "_" + IntegerToString((long)InpMagic);
}
string CycleEquityKey()
{
   return "DG_EQ_" + _Symbol + "_" + IntegerToString((long)InpMagic);
}

double NormalizeVolume(double volume)
{
   double vmin=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN);
   double vmax=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX);
   double step=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP);
   if(step<=0 || volume<vmin) return 0.0;
   volume=MathMin(volume,vmax);
   volume=MathFloor(volume/step+1e-8)*step;
   int digits=2;
   if(step>=1.0) digits=0;
   else if(step>=0.1) digits=1;
   else if(step>=0.01) digits=2;
   else if(step>=0.001) digits=3;
   else digits=4;
   return NormalizeDouble(volume,digits);
}

bool IsOurPositionSelected()
{
   return PositionGetString(POSITION_SYMBOL)==_Symbol &&
          (ulong)PositionGetInteger(POSITION_MAGIC)==InpMagic;
}

bool IsOurOrderSelected()
{
   return OrderGetString(ORDER_SYMBOL)==_Symbol &&
          (ulong)OrderGetInteger(ORDER_MAGIC)==InpMagic;
}

int CountOurPositions()
{
   int count=0;
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket>0 && IsOurPositionSelected()) count++;
   }
   return count;
}

int CountOurPending()
{
   int count=0;
   for(int i=OrdersTotal()-1;i>=0;i--)
   {
      ulong ticket=OrderGetTicket(i);
      if(ticket>0 && IsOurOrderSelected()) count++;
   }
   return count;
}

double GetDailyNetProfit()
{
   datetime dayStart=StringToTime(TimeToString(TimeCurrent(),TIME_DATE));
   double net=0.0;
   if(HistorySelect(dayStart,TimeCurrent()))
   {
      int total=HistoryDealsTotal();
      for(int i=0;i<total;i++)
      {
         ulong deal=HistoryDealGetTicket(i);
         if(deal==0) continue;
         if(HistoryDealGetString(deal,DEAL_SYMBOL)!=_Symbol ||
            (ulong)HistoryDealGetInteger(deal,DEAL_MAGIC)!=InpMagic) continue;
         net+=HistoryDealGetDouble(deal,DEAL_PROFIT)
             +HistoryDealGetDouble(deal,DEAL_SWAP)
             +HistoryDealGetDouble(deal,DEAL_COMMISSION);
      }
   }
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0 || !IsOurPositionSelected()) continue;
      net+=PositionGetDouble(POSITION_PROFIT)+PositionGetDouble(POSITION_SWAP);
   }
   return net;
}

double GetCycleNetProfit()
{
   double net=0.0;
   if(cycleStart>0 && HistorySelect(cycleStart,TimeCurrent()))
   {
      int total=HistoryDealsTotal();
      for(int i=0;i<total;i++)
      {
         ulong deal=HistoryDealGetTicket(i);
         if(deal==0) continue;
         if(HistoryDealGetString(deal,DEAL_SYMBOL)!=_Symbol ||
            (ulong)HistoryDealGetInteger(deal,DEAL_MAGIC)!=InpMagic) continue;
         // Include all matching deal charges, including commission-only deal records.
         net+=HistoryDealGetDouble(deal,DEAL_PROFIT)
             +HistoryDealGetDouble(deal,DEAL_SWAP)
             +HistoryDealGetDouble(deal,DEAL_COMMISSION);
      }
   }

   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0 || !IsOurPositionSelected()) continue;
      net+=PositionGetDouble(POSITION_PROFIT)+PositionGetDouble(POSITION_SWAP);
   }
   return net;
}

void SaveCycleState()
{
   GlobalVariableSet(CycleStartKey(),(double)cycleStart);
   GlobalVariableSet(CycleEquityKey(),cycleStartEquity);
}

void LoadOrStartCycle()
{
   if(GlobalVariableCheck(CycleStartKey()) && GlobalVariableCheck(CycleEquityKey()))
   {
      cycleStart=(datetime)GlobalVariableGet(CycleStartKey());
      cycleStartEquity=GlobalVariableGet(CycleEquityKey());
   }
   if(cycleStart<=0)
   {
      cycleStart=TimeCurrent();
      cycleStartEquity=AccountInfoDouble(ACCOUNT_EQUITY);
      SaveCycleState();
   }
}

bool SpreadAllowed()
{
   if(InpMaxSpreadPoints<=0) return true;
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
   double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   if(ask<=0 || bid<=0 || _Point<=0) return false;
   return ((ask-bid)/_Point)<=InpMaxSpreadPoints;
}

bool PlaceGrid()
{
   if(!SpreadAllowed()) return false;
   if(InpGridLevelsPerSide<1 || InpGridSpacingPoints<1 || InpBaseLot<=0 || InpLotMultiplier<1.0)
   {
      Print("Invalid grid inputs. Check levels, spacing, base lot and multiplier.");
      return false;
   }

   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
   double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   if(ask<=0 || bid<=0) return false;

   int stopsLevel=(int)SymbolInfoInteger(_Symbol,SYMBOL_TRADE_STOPS_LEVEL);
   double firstDistance=MathMax((double)InpGridSpacingPoints,(double)stopsLevel+2.0)*_Point;
   double plannedLots=0.0;
   for(int level=1;level<=InpGridLevelsPerSide;level++)
   {
      double plannedLot=NormalizeVolume(InpBaseLot*MathPow(InpLotMultiplier,level-1));
      if(plannedLot<=0.0) return false;
      plannedLots += plannedLot*2.0;
   }
   if(InpMaxTotalLots>0.0 && plannedLots>InpMaxTotalLots+1e-8)
   {
      Print("Grid not placed: planned total lots ",DoubleToString(plannedLots,3),
            " exceeds InpMaxTotalLots ",DoubleToString(InpMaxTotalLots,3));
      return false;
   }

   bool allOK=true;
   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpDeviationPoints);
   trade.SetTypeFillingBySymbol(_Symbol);

   for(int level=1;level<=InpGridLevelsPerSide;level++)
   {
      double rawLot=InpBaseLot*MathPow(InpLotMultiplier,level-1);
      double lot=NormalizeVolume(rawLot);
      if(lot<=0)
      {
         Print("Level ",level," lot is below broker minimum or invalid; skipped. Requested=",rawLot);
         allOK=false;
         continue;
      }

      double buyPrice=NormalizeDouble(ask+firstDistance*level,_Digits);
      double sellPrice=NormalizeDouble(bid-firstDistance*level,_Digits);

      bool buyOK=trade.BuyStop(lot,buyPrice,_Symbol,0.0,0.0,ORDER_TIME_GTC,0,
                               "DualGrid BUY L"+IntegerToString(level));
      if(!buyOK)
      {
         Print("Buy Stop L",level," rejected: ",trade.ResultRetcode()," ",trade.ResultRetcodeDescription());
         allOK=false;
      }

      bool sellOK=trade.SellStop(lot,sellPrice,_Symbol,0.0,0.0,ORDER_TIME_GTC,0,
                                 "DualGrid SELL L"+IntegerToString(level));
      if(!sellOK)
      {
         Print("Sell Stop L",level," rejected: ",trade.ResultRetcode()," ",trade.ResultRetcodeDescription());
         allOK=false;
      }
   }
   return allOK;
}

// Returns +1 for bullish, -1 for bearish, 0 when data is unavailable.
int GetConfirmedMarketBias()
{
   if(biasEmaHandle==INVALID_HANDLE) return 0;
   double ema[1];
   MqlRates rates[1];
   if(CopyBuffer(biasEmaHandle,0,1,1,ema)!=1) return 0;
   if(CopyRates(_Symbol,InpBiasTimeframe,1,1,rates)!=1) return 0;
   if(rates[0].close>ema[0]) return 1;
   if(rates[0].close<ema[0]) return -1;
   return 0;
}

// On a confirmed H1 EMA bias flip: close losing counter-bias positions,
// remove ALL stale pending orders, then rebuild a fresh two-sided grid around current price.
// Profitable open positions remain managed by basket-level exits.
void RefreshGridOnBiasChange()
{
   int bias=GetConfirmedMarketBias();
   if(bias==0) return;

   if(lastConfirmedBias==0)
   {
      lastConfirmedBias=bias;
      return;
   }
   if(bias==lastConfirmedBias) return;

   Print("Confirmed market bias changed: ",lastConfirmedBias>0?"BULLISH":"BEARISH",
         " -> ",bias>0?"BULLISH":"BEARISH",
         ". Closing losing counter-bias positions and refreshing both pending grids.");

   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpDeviationPoints);

   // Close only losing positions that now oppose the new confirmed bias.
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0 || !IsOurPositionSelected()) continue;
      ENUM_POSITION_TYPE type=(ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      double net=PositionGetDouble(POSITION_PROFIT)+PositionGetDouble(POSITION_SWAP);
      bool againstBias=((bias>0 && type==POSITION_TYPE_SELL) ||
                        (bias<0 && type==POSITION_TYPE_BUY));
      if(againstBias && net<0.0 && !trade.PositionClose(ticket))
         Print("Counter-bias close failed #",ticket,": ",trade.ResultRetcodeDescription());
   }

   // Delete every pending order from the old grid before placing fresh levels.
   for(int i=OrdersTotal()-1;i>=0;i--)
   {
      ulong ticket=OrderGetTicket(i);
      if(ticket>0 && IsOurOrderSelected() && !trade.OrderDelete(ticket))
         Print("Old grid order delete failed #",ticket,": ",trade.ResultRetcodeDescription());
   }

   lastConfirmedBias=bias;
   gridRefreshInProgress=true;
}



void CloseAndDeleteCycle()
{
   closingCycle=true;
   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpDeviationPoints);

   for(int i=OrdersTotal()-1;i>=0;i--)
   {
      ulong ticket=OrderGetTicket(i);
      if(ticket>0 && IsOurOrderSelected())
      {
         if(!trade.OrderDelete(ticket))
            Print("Order delete failed #",ticket,": ",trade.ResultRetcodeDescription());
      }
   }

   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket>0 && IsOurPositionSelected())
      {
         if(!trade.PositionClose(ticket))
            Print("Position close failed #",ticket,": ",trade.ResultRetcodeDescription());
      }
   }
}

void CheckBasket()
{
   if(cycleStart<=0) return;
   double basket=GetCycleNetProfit();
   bool hitTarget=(InpBasketProfitTarget>0 && basket>=InpBasketProfitTarget);
   bool hitLoss=(InpMaxBasketLoss>0 && basket<=-InpMaxBasketLoss);
   bool hitEquityDD=false;
   double dailyNet=GetDailyNetProfit();
   bool hitDailyLoss=(InpDailyLossLimit>0 && dailyNet<=-InpDailyLossLimit);

   if(InpMaxEquityDDPercent>0 && cycleStartEquity>0)
   {
      double dd=(cycleStartEquity-AccountInfoDouble(ACCOUNT_EQUITY))/cycleStartEquity*100.0;
      hitEquityDD=(dd>=InpMaxEquityDDPercent);
   }

   if(hitTarget || hitLoss || hitEquityDD || hitDailyLoss)
   {
      if(hitDailyLoss)
      {
         Print("Daily loss limit reached: ",DoubleToString(dailyNet,2),
               ". Trading paused until next server day.");
         dailyStopTriggered=true;
         pauseAfterClose=true;
      }
      if(hitTarget) Print("Basket profit target reached: ",DoubleToString(basket,2));
      if(hitLoss) Print("Maximum basket loss reached: ",DoubleToString(basket,2));
      if(hitEquityDD) Print("Maximum cycle equity drawdown reached.");
      if(hitLoss || hitEquityDD) pauseAfterClose=true;
      CloseAndDeleteCycle();
   }
}

void ManageCycle()
{
   if(closingCycle)
   {
      if(CountOurPositions()==0 && CountOurPending()==0)
      {
         closingCycle=false;
         if(dailyStopTriggered)
         {
            datetime dayStart=StringToTime(TimeToString(TimeCurrent(),TIME_DATE));
            pauseUntil=dayStart+86400;
            dailyStopTriggered=false;
         }
         else if(pauseAfterClose && InpPauseAfterLossMinutes>0)
            pauseUntil=TimeCurrent()+InpPauseAfterLossMinutes*60;
         pauseAfterClose=false;
         cycleStart=TimeCurrent();
         cycleStartEquity=AccountInfoDouble(ACCOUNT_EQUITY);
         SaveCycleState();
         Print("Previous basket fully closed. Starting a fresh dual-sided grid cycle.");
      }
      return;
   }

   RefreshGridOnBiasChange();
   CheckBasket();
   if(closingCycle) return;

   // Wait until old pending orders are actually gone, then reseed both sides.
   if(gridRefreshInProgress)
   {
      if(CountOurPending()==0)
      {
         if(PlaceGrid())
         {
            gridRefreshInProgress=false;
            Print("Fresh two-sided grid regenerated after market-bias change.");
         }
      }
      return;
   }

   // After a loss stop, wait before starting another cycle.
   if(pauseUntil>TimeCurrent()) return;

   // Start a grid only when this EA has no open positions and no pending orders.
   if(CountOurPositions()==0 && CountOurPending()==0)
   {
      cycleStart=TimeCurrent();
      cycleStartEquity=AccountInfoDouble(ACCOUNT_EQUITY);
      SaveCycleState();
      PlaceGrid();
   }
}

int OnInit()
{
   if(!MQLInfoInteger(MQL_TESTER))
   {
      Print("This EA is Strategy Tester only; it will not run on live/demo charts.");
      return INIT_FAILED;
   }
   if(InpUseM3Chart && _Period!=PERIOD_M3)
   {
      Print("Attach this EA to M3 in Strategy Tester, or set InpUseM3Chart=false.");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpGridLevelsPerSide<1 || InpGridSpacingPoints<1 ||
      InpBaseLot<=0 || InpLotMultiplier<1.0 ||
      InpBasketProfitTarget<=0 || InpMaxTotalLots<0.0 ||
      InpPauseAfterLossMinutes<0 || InpDailyLossLimit<0 ||
      InpBiasEMAPeriod<2)
      return INIT_PARAMETERS_INCORRECT;

   biasEmaHandle=iMA(_Symbol,InpBiasTimeframe,InpBiasEMAPeriod,0,MODE_EMA,PRICE_CLOSE);
   if(biasEmaHandle==INVALID_HANDLE)
   {
      Print("Failed to create bias EMA indicator handle.");
      return INIT_FAILED;
   }

   trade.SetExpertMagicNumber(InpMagic);
   LoadOrStartCycle();
   Print("Dual Grid EA initialized on ",_Symbol,
         ". Verify symbol is XM GOLD.i# and tune points/targets for the broker.");
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   SaveCycleState();
   if(biasEmaHandle!=INVALID_HANDLE)
      IndicatorRelease(biasEmaHandle);
}

void OnTick()
{
   if(!MQLInfoInteger(MQL_TESTER)) return;
   ManageCycle();
}
//+------------------------------------------------------------------+
