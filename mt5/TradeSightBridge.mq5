//| TradeSightBridge.mq5                                             |
//| Authenticated Exness execution and live position telemetry.        |
//+------------------------------------------------------------------+
#property strict

#include <Trade/Trade.mqh>

#property version   "1.31"
#property description "TradeSight authenticated terminal telemetry and optional risk-checked order execution."

input bool EnableAccountSnapshot = false;
input bool EnableRemoteTelemetry = false;
input string BridgeApiUrl = "https://goldsight-ai-api.onrender.com/api/v1/mt5-bridge/heartbeat";
input string DeviceToken = "";
input int RefreshSeconds = 5;
input int MaxPositionRecords = 50;
input int ClosedHistoryDays = 30;
input int MaxClosedTradeRecords = 50;

// Order execution is deliberately disabled until explicitly enabled in MT5.
// The server has a separate MT5_EXECUTION_ENABLED switch; both must be ON.
input bool EnableOrderExecution = false;
input bool AllowLiveTrading = false;
input double MaxRiskPercent = 5.0;
input int MaxOpenPositions = 3;
input int MaxSpreadPoints = 250;
input int MaxDeviationPoints = 30;
input int MaxEntryDeviationPoints = 100;
input int CommandPollSeconds = 2;
input string SymbolAliasXAUUSD = "XAUUSD";
input string SymbolAliasBTCUSD = "BTCUSD";
input string SymbolAliasEURUSD = "EURUSD";
input string SymbolAliasGBPUSD = "GBPUSD";

CTrade g_trade;
datetime g_lastCommandPoll = 0;

// Transient telemetry failures use exponential backoff to avoid hammering the API.
int g_heartbeatFailureCount=0;
datetime g_nextHeartbeatAttempt=0;

string JsonEscape(string value)
{
   StringReplace(value, "\\", "\\\\");
   StringReplace(value, "\"", "\\\"");
   StringReplace(value, "\r", " ");
   StringReplace(value, "\n", " ");
   return value;
}


string PositionRecordsJson()
{
   string out="[";
   int limit=MathMin(PositionsTotal(),MathMax(0,MathMin(50,MaxPositionRecords)));
   bool first=true;
   for(int i=0;i<limit;i++)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0) continue;
      if(!first) out+=",";
      first=false;
      long type=PositionGetInteger(POSITION_TYPE);
      double currentPrice=PositionGetDouble(POSITION_PRICE_CURRENT);
      int targetCount=0;
      string countKey="TS_COUNT_"+(string)ticket;
      if(GlobalVariableCheck(countKey)) targetCount=(int)GlobalVariableGet(countKey);
      targetCount=MathMax(0,MathMin(4,targetCount));

      out+="{";
      out+="\"ticket\":\""+(string)ticket+"\",";
      out+="\"symbol\":\""+JsonEscape(PositionGetString(POSITION_SYMBOL))+"\",";
      out+="\"type\":\""+(type==POSITION_TYPE_BUY ? "BUY" : "SELL")+"\",";
      out+="\"volume\":"+DoubleToString(PositionGetDouble(POSITION_VOLUME),8)+",";
      out+="\"price_open\":"+DoubleToString(PositionGetDouble(POSITION_PRICE_OPEN),8)+",";
      out+="\"price_current\":"+DoubleToString(currentPrice,8)+",";
      out+="\"stop_loss\":"+DoubleToString(PositionGetDouble(POSITION_SL),8)+",";
      out+="\"take_profit\":"+DoubleToString(PositionGetDouble(POSITION_TP),8)+",";
      out+="\"profit\":"+DoubleToString(PositionGetDouble(POSITION_PROFIT),2)+",";
      out+="\"swap\":"+DoubleToString(PositionGetDouble(POSITION_SWAP),2)+",";
      out+="\"time\":"+(string)PositionGetInteger(POSITION_TIME)+",";

      out+="\"trade_targets\":[";
      bool firstTarget=true;
      for(int target=1;target<=targetCount;target++)
      {
         string targetKey="TS_TP"+(string)target+"_"+(string)ticket;
         if(!GlobalVariableCheck(targetKey)) continue;
         if(!firstTarget) out+=",";
         firstTarget=false;
         out+=DoubleToString(GlobalVariableGet(targetKey),8);
      }
      out+="],\"reached_targets\":[";
      bool firstReached=true;
      for(int target=1;target<=targetCount;target++)
      {
         string targetKey="TS_TP"+(string)target+"_"+(string)ticket;
         string hitKey="TS_TP"+(string)target+"_HIT_"+(string)ticket;
         if(!GlobalVariableCheck(targetKey)) continue;
         double level=GlobalVariableGet(targetKey);
         bool crossed=(type==POSITION_TYPE_BUY ? currentPrice>=level : currentPrice<=level);
         bool recorded=GlobalVariableCheck(hitKey) && GlobalVariableGet(hitKey)>=1.0;
         if(crossed || recorded)
         {
            if(!firstReached) out+=",";
            firstReached=false;
            out+=(string)target;
         }
      }
      out+="]}";
   }
   return out+"]";
}

string ClosedTradeRecordsJson()
{
   string out="[";
   if(!HistorySelect(TimeCurrent()-MathMax(1,ClosedHistoryDays)*86400,TimeCurrent())) return out+"]";
   int limit=MathMax(0,MathMin(50,MaxClosedTradeRecords));
   int added=0;
   for(int i=HistoryDealsTotal()-1;i>=0 && added<limit;i--)
   {
      ulong ticket=HistoryDealGetTicket(i);
      if(ticket==0) continue;
      long entry=HistoryDealGetInteger(ticket,DEAL_ENTRY);
      if(entry!=DEAL_ENTRY_OUT && entry!=DEAL_ENTRY_OUT_BY && entry!=DEAL_ENTRY_INOUT) continue;
      if(added>0) out+=",";
      out+="{";
      out+="\"ticket\":\""+(string)ticket+"\",";
      out+="\"symbol\":\""+JsonEscape(HistoryDealGetString(ticket,DEAL_SYMBOL))+"\",";
      long type=HistoryDealGetInteger(ticket,DEAL_TYPE);
      out+="\"type\":\""+(type==DEAL_TYPE_BUY ? "BUY" : (type==DEAL_TYPE_SELL ? "SELL" : "OTHER"))+"\",";
      out+="\"volume\":"+DoubleToString(HistoryDealGetDouble(ticket,DEAL_VOLUME),2)+",";
      out+="\"price\":"+DoubleToString(HistoryDealGetDouble(ticket,DEAL_PRICE),8)+",";
      out+="\"profit\":"+DoubleToString(HistoryDealGetDouble(ticket,DEAL_PROFIT),2)+",";
      out+="\"swap\":"+DoubleToString(HistoryDealGetDouble(ticket,DEAL_SWAP),2)+",";
      out+="\"commission\":"+DoubleToString(HistoryDealGetDouble(ticket,DEAL_COMMISSION),2)+",";
      out+="\"time\":"+(string)HistoryDealGetInteger(ticket,DEAL_TIME);
      out+="}";
      added++;
   }
   return out+"]";
}

void OnInit()
{
   EventSetTimer(MathMax(5, RefreshSeconds));
   Print("TradeSight Bridge initialized. Orders remain disabled until all server, TradeSight and EA switches are enabled.");
   ReportSnapshot();
}
void OnDeinit(const int reason) { EventKillTimer(); Comment(""); }
void OnTimer() { ReportSnapshot(); ProcessNextCommand(); ManagePartialExits(); }
void OnTick() { ManagePartialExits(); }

void ReportSnapshot()
{
   long login=AccountInfoInteger(ACCOUNT_LOGIN);
   string server=AccountInfoString(ACCOUNT_SERVER);
   string company=AccountInfoString(ACCOUNT_COMPANY);
   string currency=AccountInfoString(ACCOUNT_CURRENCY);
   long leverage=AccountInfoInteger(ACCOUNT_LEVERAGE);
   string terminal=TerminalInfoString(TERMINAL_NAME);
   string version=IntegerToString((int)TerminalInfoInteger(TERMINAL_BUILD));
   bool connected=(bool)TerminalInfoInteger(TERMINAL_CONNECTED);
   long tradeMode=AccountInfoInteger(ACCOUNT_TRADE_MODE);
   string accountType=(tradeMode==ACCOUNT_TRADE_MODE_DEMO ? "DEMO" :
                       (tradeMode==ACCOUNT_TRADE_MODE_CONTEST ? "CONTEST" : "REAL"));

   string report="TradeSight MT5 Bridge | EXNESS EXECUTION LINK\n";
   report+="Broker: "+company+"\nServer: "+server+"\n";
   report+="Account type: "+accountType+"\n";
   report+="Account: "+(string)login+" | "+currency+" | 1:"+(string)leverage+"\n";
   report+="Terminal: "+terminal+" | Build "+version+"\n";
   report+="Connected: "+(connected ? "YES" : "NO")+"\n";
   report+="Open positions: "+(string)PositionsTotal()+"\n";
   report+="Remote telemetry: "+(EnableRemoteTelemetry ? "ENABLED" : "DISABLED")+"\n";
   report+="Order execution: "+(EnableOrderExecution ? "ARMED · risk checks active" : "DISABLED");
   if(EnableAccountSnapshot || EnableOrderExecution)
   {
      report+="\nBalance: "+DoubleToString(AccountInfoDouble(ACCOUNT_BALANCE),2);
      report+="\nEquity: "+DoubleToString(AccountInfoDouble(ACCOUNT_EQUITY),2);
      report+="\nFree margin: "+DoubleToString(AccountInfoDouble(ACCOUNT_MARGIN_FREE),2);
   }
   Comment(report);
   // Send telemetry while the terminal is disconnected too. This allows the
   // backend to record connected=false instead of leaving the last online
   // snapshot looking current until the heartbeat timeout expires.
   if(EnableRemoteTelemetry)
   {
      if(tradeMode!=ACCOUNT_TRADE_MODE_DEMO && tradeMode!=ACCOUNT_TRADE_MODE_REAL)
      {
         Print("TradeSight Bridge: unsupported MT5 account mode; telemetry is limited to DEMO or REAL accounts.");
         return;
      }
      // Real-account monitoring is separate from real-account order approval.
      // AllowLiveTrading remains false by default and is sent as an independent
      // terminal-side gate for the execution queue.
      SendHeartbeat(login,server,company,currency,leverage,terminal,version,connected,accountType);
   }
}

void SendHeartbeat(long login,string server,string company,string currency,long leverage,
                   string terminal,string version,bool connected,string accountType)
{
   if(StringLen(DeviceToken)<40 || StringLen(BridgeApiUrl)<12)
   { Print("TradeSight Bridge: remote telemetry enabled but URL/token is missing."); return; }

   // RefreshSeconds still controls the timer; this gate slows network retries
   // after transient 429/503/WebRequest failures without stopping chart updates.
   if(g_nextHeartbeatAttempt>0 && TimeLocal()<g_nextHeartbeatAttempt)
      return;

   string body="{";
   body+="\"broker\":\""+JsonEscape(company)+"\",";
   body+="\"server\":\""+JsonEscape(server)+"\",";
   body+="\"account_type\":\""+JsonEscape(accountType)+"\",";
   body+="\"account_login\":\""+(string)login+"\",";
   body+="\"account_currency\":\""+JsonEscape(currency)+"\",";
   body+="\"leverage\":"+(string)leverage+",";
   body+="\"terminal\":\""+JsonEscape(terminal)+"\",";
   body+="\"terminal_build\":\""+JsonEscape(version)+"\",";
   body+="\"connected\":"+(connected ? "true" : "false")+",";
   body+="\"open_positions\":"+(string)PositionsTotal()+",";
   body+="\"order_execution_enabled\":"+(CanExecuteOrders() ? "true" : "false")+",";
    body+="\"allow_live_trading\":"+(AllowLiveTrading ? "true" : "false")+",";
   body+="\"position_items\":"+PositionRecordsJson()+",";
   body+="\"recent_closed_trades\":"+ClosedTradeRecordsJson();
   if(EnableAccountSnapshot || EnableOrderExecution)
   {
      body+=",\"balance\":"+DoubleToString(AccountInfoDouble(ACCOUNT_BALANCE),2);
      body+=",\"equity\":"+DoubleToString(AccountInfoDouble(ACCOUNT_EQUITY),2);
      body+=",\"free_margin\":"+DoubleToString(AccountInfoDouble(ACCOUNT_MARGIN_FREE),2);
   }
   body+="}";

   char data[],response[];
   string response_headers;
   int bytes=StringToCharArray(body,data,0,WHOLE_ARRAY,CP_UTF8);
   if(bytes>0) ArrayResize(data,bytes-1);
   string headers="Content-Type: application/json\r\nAuthorization: Bearer "+DeviceToken+"\r\n";
   ResetLastError();
   int status=WebRequest("POST",BridgeApiUrl,headers,8000,data,response,response_headers);
   int terminalError=GetLastError();

   if(status==200)
   {
      g_heartbeatFailureCount=0;
      g_nextHeartbeatAttempt=0;
      Print("TradeSight Bridge: read-only telemetry accepted.");
      return;
   }

   g_heartbeatFailureCount++;
   int exponent=MathMin(g_heartbeatFailureCount-1,4);
   int retrySeconds=(int)MathMin(300.0,30.0*MathPow(2.0,exponent));
   if(status!=429 && status!=503 && status!=-1 && !(status==1003 && terminalError==5203))
      retrySeconds=(int)MathMin(300.0,60.0*MathPow(2.0,MathMin(exponent,3)));

   g_nextHeartbeatAttempt=TimeLocal()+retrySeconds;

   string responseBody=CharArrayToString(response,0,-1,CP_UTF8);
   StringReplace(responseBody,"\r"," ");
   StringReplace(responseBody,"\n"," ");
   if(StringLen(responseBody)>320)
      responseBody=StringSubstr(responseBody,0,320);

   Print("TradeSight Bridge: telemetry failed. HTTP=",status,
         " terminal_error=",terminalError,
         " retry_in_seconds=",retrySeconds,
         " response_body=",responseBody);
}
//+------------------------------------------------------------------+


string BridgeBaseUrl()
{
   int marker=StringFind(BridgeApiUrl,"/heartbeat");
   if(marker>=0) return StringSubstr(BridgeApiUrl,0,marker);
   int slash=StringLen(BridgeApiUrl);
   while(slash>0 && StringGetCharacter(BridgeApiUrl,slash-1)=='/') slash--;
   return StringSubstr(BridgeApiUrl,0,slash);
}

string BridgeEndpoint(string path)
{
   return BridgeBaseUrl()+path;
}

string JsonStringValue(string json,string key)
{
   string needle="\""+key+"\"";
   int pos=StringFind(json,needle);
   if(pos<0) return "";
   pos=StringFind(json,":",pos);
   if(pos<0) return "";
   pos++;
   while(pos<StringLen(json) && (StringGetCharacter(json,pos)==' ' || StringGetCharacter(json,pos)=='\r' || StringGetCharacter(json,pos)=='\n')) pos++;
   if(pos>=StringLen(json) || StringGetCharacter(json,pos)!='"') return "";
   pos++;
   string value="";
   bool escaped=false;
   for(int i=pos;i<StringLen(json);i++)
   {
      ushort ch=StringGetCharacter(json,i);
      if(escaped) { value+=ShortToString(ch); escaped=false; continue; }
      if(ch=='\\') { escaped=true; continue; }
      if(ch=='"') break;
      value+=ShortToString(ch);
   }
   return value;
}

double JsonNumberValue(string json,string key,double fallback=0.0)
{
   string needle="\""+key+"\"";
   int pos=StringFind(json,needle);
   if(pos<0) return fallback;
   pos=StringFind(json,":",pos);
   if(pos<0) return fallback;
   pos++;
   while(pos<StringLen(json) && StringGetCharacter(json,pos)==' ') pos++;
   int end=pos;
   while(end<StringLen(json))
   {
      ushort ch=StringGetCharacter(json,end);
      if(ch==',' || ch=='}' || ch==']' || ch==' ' || ch=='\r' || ch=='\n') break;
      end++;
   }
   if(end<=pos) return fallback;
   return StringToDouble(StringSubstr(json,pos,end-pos));
}

int JsonNumberArray(string json,string key,double &values[])
{
   ArrayResize(values,0);
   string needle="\""+key+"\"";
   int pos=StringFind(json,needle);
   if(pos<0) return 0;
   pos=StringFind(json,"[",pos);
   if(pos<0) return 0;
   pos++;
   string number="";
   for(int i=pos;i<StringLen(json);i++)
   {
      ushort ch=StringGetCharacter(json,i);
      bool numeric=(ch>='0' && ch<='9') || ch=='-' || ch=='+' || ch=='.' || ch=='e' || ch=='E';
      if(numeric) number+=ShortToString(ch);
      else
      {
         if(StringLen(number)>0)
         {
            int n=ArraySize(values);
            ArrayResize(values,n+1);
            values[n]=StringToDouble(number);
            number="";
         }
         if(ch==']') break;
      }
   }
   return ArraySize(values);
}

int HttpGet(string url,string &body)
{
   char data[],response[];
   string responseHeaders;
   ArrayResize(data,0);
   string headers="Authorization: Bearer "+DeviceToken+"\r\n";
   ResetLastError();
   int status=WebRequest("GET",url,headers,8000,data,response,responseHeaders);
   body=CharArrayToString(response,0,-1,CP_UTF8);
   if(status==-1) Print("TradeSight Bridge GET failed. URL=",url," error=",GetLastError());
   return status;
}

int HttpPostJson(string url,string body,string &responseBody)
{
   char data[],response[];
   string responseHeaders;
   int bytes=StringToCharArray(body,data,0,WHOLE_ARRAY,CP_UTF8);
   if(bytes>0) ArrayResize(data,bytes-1);
   string headers="Content-Type: application/json\r\nAuthorization: Bearer "+DeviceToken+"\r\n";
   ResetLastError();
   int status=WebRequest("POST",url,headers,8000,data,response,responseHeaders);
   responseBody=CharArrayToString(response,0,-1,CP_UTF8);
   if(status==-1) Print("TradeSight Bridge POST failed. URL=",url," error=",GetLastError());
   return status;
}

bool CanExecuteOrders()
{
   if(!EnableRemoteTelemetry || !EnableOrderExecution) return false;
   if(!TerminalInfoInteger(TERMINAL_CONNECTED) ||
      !TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) ||
      !MQLInfoInteger(MQL_TRADE_ALLOWED)) return false;
   long mode=AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(mode==ACCOUNT_TRADE_MODE_DEMO) return true;
   if(mode==ACCOUNT_TRADE_MODE_REAL && AllowLiveTrading) return true;
   return false;
}

string ResolveSymbol(string symbol)
{
   if(symbol=="XAUUSD" && StringLen(SymbolAliasXAUUSD)>0) return SymbolAliasXAUUSD;
   if(symbol=="BTCUSD" && StringLen(SymbolAliasBTCUSD)>0) return SymbolAliasBTCUSD;
   if(symbol=="EURUSD" && StringLen(SymbolAliasEURUSD)>0) return SymbolAliasEURUSD;
   if(symbol=="GBPUSD" && StringLen(SymbolAliasGBPUSD)>0) return SymbolAliasGBPUSD;
   return symbol;
}

string CommandComment(string commandId)
{
   return "TS:"+StringSubstr(commandId,0,18);
}

bool HasCommandInHistory(string tag)
{
   for(int i=0;i<PositionsTotal();i++)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0) continue;
      if(StringFind(PositionGetString(POSITION_COMMENT),tag)==0) return true;
   }
   if(HistorySelect(TimeCurrent()-86400*30,TimeCurrent()))
   {
      for(int i=HistoryOrdersTotal()-1;i>=0;i--)
      {
         ulong ticket=HistoryOrderGetTicket(i);
         if(ticket>0 && StringFind(HistoryOrderGetString(ticket,ORDER_COMMENT),tag)==0) return true;
      }
      for(int i=HistoryDealsTotal()-1;i>=0;i--)
      {
         ulong ticket=HistoryDealGetTicket(i);
         if(ticket>0 && StringFind(HistoryDealGetString(ticket,DEAL_COMMENT),tag)==0) return true;
      }
   }
   return false;
}

// Recover the original broker fill when MT5 submitted an order but the
// previous HTTP acknowledgement was lost. Never submit the same order again.
bool RecoverExecutedCommand(string commandId,string tag,string requestedSymbol,string requestedSide)
{
   if(!HistorySelect(TimeCurrent()-86400*30,TimeCurrent())) return false;
   ulong matchedOrder=0;
   for(int i=HistoryOrdersTotal()-1;i>=0;i--)
   {
      ulong historicalOrder=HistoryOrderGetTicket(i);
      if(historicalOrder>0 && StringFind(HistoryOrderGetString(historicalOrder,ORDER_COMMENT),tag)==0)
      {
         matchedOrder=historicalOrder;
         break;
      }
   }
   for(int i=HistoryDealsTotal()-1;i>=0;i--)
   {
      ulong deal=HistoryDealGetTicket(i);
      if(deal==0) continue;
      bool commentMatch=(StringFind(HistoryDealGetString(deal,DEAL_COMMENT),tag)==0);
      bool orderMatch=(matchedOrder>0 && (ulong)HistoryDealGetInteger(deal,DEAL_ORDER)==matchedOrder);
      if(!commentMatch && !orderMatch) continue;
      if((ENUM_DEAL_ENTRY)HistoryDealGetInteger(deal,DEAL_ENTRY)!=DEAL_ENTRY_IN) continue;

      ENUM_DEAL_TYPE dealType=(ENUM_DEAL_TYPE)HistoryDealGetInteger(deal,DEAL_TYPE);
      string side=(dealType==DEAL_TYPE_BUY ? "BUY" : dealType==DEAL_TYPE_SELL ? "SELL" : "");
      if(side!=requestedSide) continue;

      string symbol=HistoryDealGetString(deal,DEAL_SYMBOL);
      if(symbol!=requestedSymbol) continue;

      ulong orderTicket=(ulong)HistoryDealGetInteger(deal,DEAL_ORDER);
      ulong positionId=(ulong)HistoryDealGetInteger(deal,DEAL_POSITION_ID);
      ulong positionTicket=positionId;
      for(int p=0;p<PositionsTotal();p++)
      {
         ulong currentTicket=PositionGetTicket(p);
         if(currentTicket==0) continue;
         if((ulong)PositionGetInteger(POSITION_IDENTIFIER)==positionId)
         {
            positionTicket=currentTicket;
            break;
         }
      }

      int digits=(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS);
      string recovered="{\"status\":\"FILLED\"";
      recovered+=",\"broker_order_ticket\":\""+(string)orderTicket+"\"";
      recovered+=",\"broker_deal_ticket\":\""+(string)deal+"\"";
      recovered+=",\"position_ticket\":\""+(string)positionTicket+"\"";
      recovered+=",\"symbol\":\""+JsonEscape(symbol)+"\"";
      recovered+=",\"side\":\""+side+"\"";
      recovered+=",\"volume\":"+DoubleToString(HistoryDealGetDouble(deal,DEAL_VOLUME),8);
      recovered+=",\"fill_price\":"+DoubleToString(HistoryDealGetDouble(deal,DEAL_PRICE),digits);
      recovered+=",\"retcode\":\"RECOVERED\"";
      recovered+=",\"retcode_text\":\"Recovered the original Exness fill from MT5 deal history.\"}";
      ReportCommandResult(commandId,recovered);
      return true;
   }
   return false;
}

void ReportCommandResult(string commandId,string resultJson)
{
   string responseBody="";
   string url=BridgeEndpoint("/orders/"+commandId+"/result");
   int status=HttpPostJson(url,resultJson,responseBody);
   if(status!=200)
      Print("TradeSight Bridge could not acknowledge order result. HTTP=",status," body=",StringSubstr(responseBody,0,240));
}

void RejectCommand(string commandId,string reason)
{
   string payload="{\"status\":\"REJECTED\",\"reason\":\""+JsonEscape(reason)+"\"}";
   ReportCommandResult(commandId,payload);
}

int VolumePrecision(double step)
{
   for(int digits=0;digits<=8;digits++)
      if(MathAbs(step-NormalizeDouble(step,digits))<1e-9) return digits;
   return 8;
}

double CalculateRiskVolume(string symbol,string side,double entry,double stopLoss,double riskPercent,string &reason)
{
   reason="";
   double equity=AccountInfoDouble(ACCOUNT_EQUITY);
   double freeMargin=AccountInfoDouble(ACCOUNT_MARGIN_FREE);
   if(equity<=0 || freeMargin<=0 || riskPercent<=0 || riskPercent>MaxRiskPercent || riskPercent>5.0)
   {
      reason="Invalid equity, free margin or configured risk percentage.";
      return 0.0;
   }

   ENUM_ORDER_TYPE orderType=(side=="BUY" ? ORDER_TYPE_BUY : ORDER_TYPE_SELL);
   double oneLotPnl=0.0;
   if(!OrderCalcProfit(orderType,symbol,1.0,entry,stopLoss,oneLotPnl) || oneLotPnl>=0)
   {
      reason="MT5 could not calculate the one-lot loss at the requested stop-loss.";
      return 0.0;
   }

   double riskBudget=equity*riskPercent/100.0;
   double rawVolume=riskBudget/MathAbs(oneLotPnl);
   double minVolume=SymbolInfoDouble(symbol,SYMBOL_VOLUME_MIN);
   double maxVolume=SymbolInfoDouble(symbol,SYMBOL_VOLUME_MAX);
   double step=SymbolInfoDouble(symbol,SYMBOL_VOLUME_STEP);
   if(step<=0 || minVolume<=0 || maxVolume<minVolume)
   {
      reason="The broker returned invalid volume constraints.";
      return 0.0;
   }

   double volume=MathFloor(rawVolume/step+1e-10)*step;
   volume=NormalizeDouble(volume,VolumePrecision(step));
   if(volume<minVolume-1e-9)
   {
      reason="The broker minimum lot would exceed the selected risk budget. Reduce risk or increase account equity.";
      return 0.0;
   }
   if(volume>maxVolume) volume=maxVolume;

   double projectedLoss=0.0;
   if(!OrderCalcProfit(orderType,symbol,volume,entry,stopLoss,projectedLoss) ||
      projectedLoss>=0 || MathAbs(projectedLoss)>riskBudget+0.01)
   {
      reason="Calculated position size exceeds the selected risk budget.";
      return 0.0;
   }

   double requiredMargin=0.0;
   if(!OrderCalcMargin(orderType,symbol,volume,entry,requiredMargin) || requiredMargin<=0)
   {
      reason="MT5 could not calculate the required order margin.";
      return 0.0;
   }
   if(requiredMargin>freeMargin*0.50)
   {
      reason="The order would use more than 50% of available free margin.";
      return 0.0;
   }
   return volume;
}

void SavePositionTargets(string symbol,double &targets[],int targetCount)
{
   if(!PositionSelect(symbol)) return;
   ulong ticket=(ulong)PositionGetInteger(POSITION_TICKET);
   GlobalVariableSet("TS_INIT_"+(string)ticket,PositionGetDouble(POSITION_VOLUME));
   GlobalVariableSet("TS_COUNT_"+(string)ticket,(double)targetCount);
   for(int i=0;i<targetCount;i++)
   {
      GlobalVariableSet("TS_TP"+(string)(i+1)+"_"+(string)ticket,targets[i]);
      GlobalVariableSet("TS_TP"+(string)(i+1)+"_DONE_"+(string)ticket,0.0);
   }
}

void ExecuteOpenCommand(string json,string commandId)
{
   string sourceSymbol=JsonStringValue(json,"symbol");
   string symbol=ResolveSymbol(sourceSymbol);
   string side=JsonStringValue(json,"side");
   double signalEntry=JsonNumberValue(json,"entry");
   double stopLoss=JsonNumberValue(json,"stop_loss");
   double riskPercent=JsonNumberValue(json,"risk_percent");
   int serverMaxOpenPositions=(int)JsonNumberValue(json,"max_open_positions");
   // Commands from the current TradeSight API always include this setting.
   // Default to the three-position hard ceiling only for pre-update queued commands.
   if(serverMaxOpenPositions<=0) serverMaxOpenPositions=3;
   serverMaxOpenPositions=(int)MathMin(3,serverMaxOpenPositions);
   double targets[];
   int targetCount=JsonNumberArray(json,"take_profits",targets);

   if(StringLen(symbol)==0 || (side!="BUY" && side!="SELL") ||
      signalEntry<=0 || stopLoss<=0 || targetCount<3 || targetCount>4)
   { RejectCommand(commandId,"Malformed live order command. A valid entry, stop-loss and three or four targets are required."); return; }

   if(!SymbolSelect(symbol,true))
   { RejectCommand(commandId,"Exness symbol is not available in Market Watch: "+symbol); return; }

   MqlTick tick;
   if(!SymbolInfoTick(symbol,tick) || tick.bid<=0 || tick.ask<=0 ||
      tick.time<=0 || TimeCurrent()-tick.time>15)
   { RejectCommand(commandId,"No fresh Exness broker tick is available for "+symbol+"."); return; }

   double point=SymbolInfoDouble(symbol,SYMBOL_POINT);
   if(point<=0)
   { RejectCommand(commandId,"Exness returned an invalid point size for this symbol."); return; }
   double spread=(tick.ask-tick.bid)/point;
   if(MaxSpreadPoints>0 && spread>MaxSpreadPoints)
   { RejectCommand(commandId,"Exness spread is above the configured maximum."); return; }

   double entry=(side=="BUY" ? tick.ask : tick.bid);
   if(MathAbs(entry-signalEntry)/point>MathMax(1,MaxEntryDeviationPoints))
   { RejectCommand(commandId,"Exness price moved too far from the signal entry. Wait for a fresh setup."); return; }

   int allowedOpenPositions=(int)MathMin(serverMaxOpenPositions,MathMin(3,MathMax(1,MaxOpenPositions)));
   if(PositionsTotal()>=allowedOpenPositions)
   {
      RejectCommand(commandId,"The MT5 account has reached the TradeSight maximum open-position setting ("+(string)allowedOpenPositions+").");
      return;
   }
   if(PositionSelect(symbol))
   { RejectCommand(commandId,"A position is already open for this Exness symbol."); return; }

   if(side=="BUY")
   {
      if(!(stopLoss<entry && entry<targets[0]))
      { RejectCommand(commandId,"Current Exness ask invalidated the BUY stop-loss/target geometry."); return; }
      for(int i=1;i<targetCount;i++)
         if(targets[i]<=targets[i-1])
         { RejectCommand(commandId,"BUY targets are not strictly ascending."); return; }
   }
   else
   {
      if(!(stopLoss>entry && entry>targets[0]))
      { RejectCommand(commandId,"Current Exness bid invalidated the SELL stop-loss/target geometry."); return; }
      for(int i=1;i<targetCount;i++)
         if(targets[i]>=targets[i-1])
         { RejectCommand(commandId,"SELL targets are not strictly descending."); return; }
   }

   string riskReason="";
   double volume=CalculateRiskVolume(symbol,side,entry,stopLoss,riskPercent,riskReason);
   if(volume<=0)
   { RejectCommand(commandId,riskReason); return; }

   string tag=CommandComment(commandId);
   if(HasCommandInHistory(tag))
   {
      if(!RecoverExecutedCommand(commandId,tag,symbol,side))
         RejectCommand(commandId,"This command already exists in MT5 history but no matching opening fill could be recovered. Duplicate execution was blocked.");
      return;
   }

   g_trade.SetExpertMagicNumber(20261207);
   g_trade.SetDeviationInPoints((ulong)MathMax(0,MaxDeviationPoints));
   g_trade.SetTypeFillingBySymbol(symbol);
   double finalTarget=targets[targetCount-1];
   bool sent=(side=="BUY")
      ? g_trade.Buy(volume,symbol,0.0,stopLoss,finalTarget,tag)
      : g_trade.Sell(volume,symbol,0.0,stopLoss,finalTarget,tag);

   uint retcode=g_trade.ResultRetcode();
   bool filled=sent && (retcode==TRADE_RETCODE_DONE || retcode==TRADE_RETCODE_DONE_PARTIAL);
   if(!filled)
   {
      RejectCommand(commandId,"Exness rejected the order: "+g_trade.ResultRetcodeDescription());
      return;
   }

   ulong orderTicket=g_trade.ResultOrder();
   ulong dealTicket=g_trade.ResultDeal();
   double fillPrice=g_trade.ResultPrice();
   ulong positionTicket=0;
   if(PositionSelect(symbol))
   {
      positionTicket=(ulong)PositionGetInteger(POSITION_TICKET);
      SavePositionTargets(symbol,targets,targetCount);
   }

   string result="{\"status\":\"FILLED\"";
   result+=",\"broker_order_ticket\":\""+(string)orderTicket+"\"";
   result+=",\"broker_deal_ticket\":\""+(string)dealTicket+"\"";
   result+=",\"position_ticket\":\""+(string)positionTicket+"\"";
   result+=",\"symbol\":\""+JsonEscape(symbol)+"\"";
   result+=",\"side\":\""+side+"\"";
   result+=",\"volume\":"+DoubleToString(volume,VolumePrecision(SymbolInfoDouble(symbol,SYMBOL_VOLUME_STEP)));
   result+=",\"fill_price\":"+DoubleToString(fillPrice,(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS));
   result+=",\"stop_loss\":"+DoubleToString(stopLoss,(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS));
   result+=",\"take_profit\":"+DoubleToString(finalTarget,(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS));
   result+=",\"retcode\":\""+(string)retcode+"\"";
   result+=",\"retcode_text\":\""+JsonEscape(g_trade.ResultRetcodeDescription())+"\"}";
   ReportCommandResult(commandId,result);
}

void ExecuteCloseCommand(string json,string commandId)
{
   string ticketText=JsonStringValue(json,"ticket");
   string symbol=JsonStringValue(json,"symbol");
   ulong ticket=(ulong)StringToInteger(ticketText);
   if(ticket==0 || !PositionSelectByTicket(ticket))
   { RejectCommand(commandId,"The requested MT5 position is no longer open."); return; }

   string actualSymbol=PositionGetString(POSITION_SYMBOL);
   if(actualSymbol!=symbol)
   { RejectCommand(commandId,"The MT5 ticket does not match the requested symbol."); return; }

   g_trade.SetDeviationInPoints((ulong)MathMax(0,MaxDeviationPoints));
   bool closed=g_trade.PositionClose(ticket,(ulong)MathMax(0,MaxDeviationPoints));
   uint retcode=g_trade.ResultRetcode();
   if(!closed || (retcode!=TRADE_RETCODE_DONE && retcode!=TRADE_RETCODE_DONE_PARTIAL))
   { RejectCommand(commandId,"MT5 rejected the close request: "+g_trade.ResultRetcodeDescription()); return; }

   string result="{\"status\":\"FILLED\",\"broker_order_ticket\":\""+(string)g_trade.ResultOrder()+"\"";
   result+=",\"broker_deal_ticket\":\""+(string)g_trade.ResultDeal()+"\"";
   result+=",\"symbol\":\""+JsonEscape(actualSymbol)+"\"";
   result+=",\"volume\":"+DoubleToString(g_trade.ResultVolume(),2);
   result+=",\"fill_price\":"+DoubleToString(g_trade.ResultPrice(),(int)SymbolInfoInteger(actualSymbol,SYMBOL_DIGITS));
   result+=",\"retcode\":\""+(string)retcode+"\"}";
   ReportCommandResult(commandId,result);
}

void ProcessNextCommand()
{
   if(!CanExecuteOrders()) return;
   if(g_lastCommandPoll>0 && TimeLocal()-g_lastCommandPoll<MathMax(1,CommandPollSeconds)) return;
   g_lastCommandPoll=TimeLocal();

   string body="";
   int status=HttpGet(BridgeEndpoint("/orders/next"),body);
   if(status!=200) return;
   if(JsonStringValue(body,"status")!="command") return;

   string commandId=JsonStringValue(body,"command_id");
   string action=JsonStringValue(body,"action");
   if(StringLen(commandId)<16) return;

   string tag=CommandComment(commandId);
   if(action=="OPEN" && HasCommandInHistory(tag))
   {
      RejectCommand(commandId,"Duplicate execution was blocked; the original order remains in MT5 history.");
      return;
   }
   if(action=="OPEN") ExecuteOpenCommand(body,commandId);
   else if(action=="CLOSE") ExecuteCloseCommand(body,commandId);
   else RejectCommand(commandId,"Unsupported MT5 command action.");
}

void ManagePartialExits()
{
   if(!EnableOrderExecution || !TerminalInfoInteger(TERMINAL_CONNECTED)) return;
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0) continue;
      // A terminal-side target record marks TradeSight-created positions.
      // Do not rely on the broker preserving the original order comment.
      string countKey="TS_COUNT_"+(string)ticket;
      if(!GlobalVariableCheck(countKey)) continue;
      int targetCount=MathMax(0,MathMin(4,(int)GlobalVariableGet(countKey)));
      if(targetCount<2) continue;

      string symbol=PositionGetString(POSITION_SYMBOL);
      long type=PositionGetInteger(POSITION_TYPE);
      MqlTick tick;
      if(!SymbolInfoTick(symbol,tick)) continue;
      double currentPrice=(type==POSITION_TYPE_BUY ? tick.bid : tick.ask);

      // Each target before the final target closes half of the remaining volume.
      // The final target remains attached as the broker-side take profit.
      for(int target=1;target<targetCount;target++)
      {
         string targetKey="TS_TP"+(string)target+"_"+(string)ticket;
         string doneKey="TS_TP"+(string)target+"_DONE_"+(string)ticket;
         string hitKey="TS_TP"+(string)target+"_HIT_"+(string)ticket;
         if(!GlobalVariableCheck(targetKey)) continue;

         double level=GlobalVariableGet(targetKey);
         bool reached=(type==POSITION_TYPE_BUY ? currentPrice>=level : currentPrice<=level);
         if(!reached) continue;
         GlobalVariableSet(hitKey,1.0);
         if(GlobalVariableCheck(doneKey) && GlobalVariableGet(doneKey)>=1.0) continue;

         if(!PositionSelectByTicket(ticket)) break;
         double volume=PositionGetDouble(POSITION_VOLUME);
         double minimum=SymbolInfoDouble(symbol,SYMBOL_VOLUME_MIN);
         double step=SymbolInfoDouble(symbol,SYMBOL_VOLUME_STEP);
         if(step<=0 || volume<=minimum) continue;

         double closeVolume=MathFloor((volume*0.5)/step+1e-8)*step;
         closeVolume=NormalizeDouble(closeVolume,VolumePrecision(step));
         if(closeVolume<minimum || volume-closeVolume<minimum) continue;

         g_trade.SetDeviationInPoints((ulong)MathMax(0,MaxDeviationPoints));
         bool closed=false;
         if((ENUM_ACCOUNT_MARGIN_MODE)AccountInfoInteger(ACCOUNT_MARGIN_MODE)==ACCOUNT_MARGIN_MODE_RETAIL_HEDGING)
            closed=g_trade.PositionClosePartial(ticket,closeVolume,(ulong)MathMax(0,MaxDeviationPoints));
         else if(type==POSITION_TYPE_BUY)
            closed=g_trade.Sell(closeVolume,symbol,0.0,0.0,0.0,"TS partial TP"+(string)target);
         else
            closed=g_trade.Buy(closeVolume,symbol,0.0,0.0,0.0,"TS partial TP"+(string)target);

         uint retcode=g_trade.ResultRetcode();
         if(closed && (retcode==TRADE_RETCODE_DONE || retcode==TRADE_RETCODE_DONE_PARTIAL))
         {
            GlobalVariableSet(doneKey,1.0);
            Print("TradeSight partial exit confirmed at TP",target,". Position=",ticket," volume=",closeVolume);
         }
      }
   }
}

//+------------------------------------------------------------------+
