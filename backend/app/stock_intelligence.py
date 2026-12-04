"""Multi-country equity screener. Indicative Yahoo chart data; no orders."""
from __future__ import annotations
import json,re,time,os,math,urllib.parse,urllib.request,urllib.error,html
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime,timezone
UNIVERSE={
"NG":{"name":"Nigeria · NGX","flag":"🇳🇬","currency":"NGN","benchmark":"^NGSEINDX","benchmark_name":"NGX All-Share Index","symbols":{"GTCO.NG":"GTCO","ZENITHBANK.NG":"Zenith Bank","UBA.NG":"UBA","DANGCEM.NG":"Dangote Cement","MTNN.NG":"MTN Nigeria","SEPLAT.NG":"Seplat Energy","PRESCO.NG":"Presco"}},
"US":{"name":"United States · NYSE/Nasdaq","flag":"🇺🇸","currency":"USD","benchmark":"^GSPC","benchmark_name":"S&P 500","symbols":{"AAPL":"Apple","MSFT":"Microsoft","NVDA":"NVIDIA","AMZN":"Amazon","GOOGL":"Alphabet","JPM":"JPMorgan"}},
"GB":{"name":"United Kingdom · LSE","flag":"🇬🇧","currency":"GBP","benchmark":"^FTSE","benchmark_name":"FTSE 100","symbols":{"HSBA.L":"HSBC","SHEL.L":"Shell","AZN.L":"AstraZeneca","BP.L":"BP","ULVR.L":"Unilever"}},
"CA":{"name":"Canada · TSX","flag":"🇨🇦","currency":"CAD","benchmark":"^GSPTSE","benchmark_name":"S&P/TSX Composite","symbols":{"RY.TO":"RBC","SHOP.TO":"Shopify","ENB.TO":"Enbridge","TD.TO":"TD Bank"}},
"ZA":{"name":"South Africa · JSE","flag":"🇿🇦","currency":"ZAR","benchmark":"^JTOPI","benchmark_name":"FTSE/JSE All Share","symbols":{"NPN.JO":"Prosus","AGL.JO":"Anglo American","SBK.JO":"Standard Bank","MTN.JO":"MTN Group"}},
"IN":{"name":"India · NSE","flag":"🇮🇳","currency":"INR","benchmark":"^NSEI","benchmark_name":"NIFTY 50","symbols":{"RELIANCE.NS":"Reliance","TCS.NS":"TCS","HDFCBANK.NS":"HDFC Bank","INFY.NS":"Infosys"}},
"DE":{"name":"Germany · Xetra","flag":"🇩🇪","currency":"EUR","benchmark":"^GDAXI","benchmark_name":"DAX","symbols":{"SAP.DE":"SAP","SIE.DE":"Siemens","ALV.DE":"Allianz","DTE.DE":"Deutsche Telekom"}},
"AU":{"name":"Australia · ASX","flag":"🇦🇺","currency":"AUD","benchmark":"^AXJO","benchmark_name":"S&P/ASX 200","symbols":{"CBA.AX":"Commonwealth Bank","BHP.AX":"BHP","CSL.AX":"CSL","WBC.AX":"Westpac"}}}
# Exchange-wide market-cap snapshots. Values are in the explicitly tagged
# currency and scale; they are NOT converted to the country's quote currency.
# Most values use USD millions and the July 2026 snapshot. GB is a distinct
# GBP-denominated September 2026 snapshot; its date/source must remain visible.
# India uses NSE only (BSE/NSE listings overlap); US combines NYSE and Nasdaq.
WFE_MARKET_CAP={
 "GB":{"value_millions":2886814.0,"currency":"GBP","source":"FTSE Russell / London Stock Exchange","as_of":"30 September 2026","exchanges":"FTSE All-Share · 98–99% UK market coverage"},
 "US":{"value_usd_millions":76031416.94,"currency":"USD","source":"World Federation of Exchanges","as_of":"July 2026","exchanges":"NYSE + Nasdaq"},
 "CA":{"value_usd_millions":5021712.05,"currency":"USD","source":"World Federation of Exchanges","as_of":"July 2026","exchanges":"TMX Group"},
 "IN":{"value_usd_millions":4822027.26,"currency":"USD","source":"World Federation of Exchanges","as_of":"July 2026","exchanges":"National Stock Exchange of India"},
 "DE":{"value_usd_millions":2856210.23,"currency":"USD","source":"World Federation of Exchanges","as_of":"July 2026","exchanges":"Deutsche Boerse AG"},
 "ZA":{"value_usd_millions":1485471.64,"currency":"USD","source":"World Federation of Exchanges","as_of":"July 2026","exchanges":"Johannesburg Stock Exchange"},
 "AU":{"value_usd_millions":2227036.31,"currency":"USD","source":"World Federation of Exchanges","as_of":"July 2026","exchanges":"ASX"},
}
WFE_MARKET_CAP_AS_OF="July 2026"
CACHE={}
FMP_FUNDAMENTALS_TTL_SECONDS=12*60*60
FMP_CACHE: dict[str, tuple[float, dict]] = {}

FUNDAMENTAL_COVERAGE_FIELDS = (
    "pe_ratio", "pb_ratio", "eps", "roe", "roa",
    "profit_margin", "debt_equity", "current_ratio", "dividend_yield",
)


def research_coverage(fundamentals: dict | None, status: str | None = None) -> dict:
    """Report provider-supplied company-ratio coverage; never rate a stock."""
    values = fundamentals if isinstance(fundamentals, dict) else {}
    available = [
        field for field in FUNDAMENTAL_COVERAGE_FIELDS
        if isinstance(values.get(field), (int, float))
        and not isinstance(values.get(field), bool)
        and math.isfinite(float(values.get(field)))
    ]
    total = len(FUNDAMENTAL_COVERAGE_FIELDS)
    count = len(available)
    return {
        "available_fields": count,
        "total_fields": total,
        "coverage_percent": round(count / total * 100),
        "available": available,
        "status": "GOOD" if count >= 7 else "PARTIAL" if count >= 3 else "LIMITED",
        "provider_status": status or ("AVAILABLE" if count else "NOT_AVAILABLE"),
        "is_investment_rating": False,
    }
def _coverage_status(requested, rows, benchmark):
 """Conservative completeness label for watchlist and benchmark data."""
 returned=len(rows)
 fresh=returned==requested and all(row.get("fresh") is True for row in rows)
 benchmark_usable=bool(benchmark and benchmark.get("status") in ("LIVE","DELAYED"))
 if returned==0 and not benchmark_usable: return "OFFLINE"
 if fresh and benchmark_usable: return "LIVE"
 return "PARTIAL"
def _fmp_number(value):
 try:
  number=float(value)
  return number if number==number and abs(number)!=float("inf") else None
 except (TypeError,ValueError):
  return None

def _as_percent(value):
 number=_fmp_number(value)
 if number is None: return None
 return round(number*100,2) if abs(number)<=1 else round(number,2)

def _normalise_fmp_ratio(row):
 if not isinstance(row,dict): return {}
 return {
  "pe_ratio":_fmp_number(row.get("priceToEarningsRatio")),
  "pb_ratio":_fmp_number(row.get("priceToBookRatio")),
  "roe":_as_percent(row.get("returnOnEquity")),
  "roa":_as_percent(row.get("returnOnAssets")),
  "debt_equity":_fmp_number(row.get("debtToEquityRatio")),
  "profit_margin":_as_percent(row.get("netProfitMargin")),
  "gross_margin":_as_percent(row.get("grossProfitMargin")),
  "current_ratio":_fmp_number(row.get("currentRatio")),
  "quick_ratio":_fmp_number(row.get("quickRatio")),
  "dividend_yield":_as_percent(row.get("dividendYieldPercentage",row.get("dividendYield"))),
  "dividend_per_share":_fmp_number(row.get("dividendPerShare",row.get("dividendsPerShare"))),
  "eps":_fmp_number(row.get("netIncomePerShare",row.get("eps"))),
  "reported_currency":row.get("reportedCurrency"),
  "period":row.get("period"),
  "fiscal_year":row.get("fiscalYear"),
  "updated_at":row.get("date"),
  "source":"Financial Modeling Prep",
 }

def _fmp_get(endpoint,ticker,key):
 params={"symbol":ticker,"apikey":key}
 if endpoint=="ratios": params.update({"period":"FY","limit":1})
 else: params.update({"limit":100})
 url="https://financialmodelingprep.com/stable/"+endpoint+"?"+urllib.parse.urlencode(params)
 request=urllib.request.Request(url,headers={"User-Agent":"TradeSight/1.0","Accept":"application/json"})
 with urllib.request.urlopen(request,timeout=7) as response:
  payload=json.loads(response.read(700000).decode("utf-8"))
 if isinstance(payload,dict) and (payload.get("Error Message") or payload.get("error")):
  raise ValueError("FMP returned an unavailable dataset")
 return payload

def _next_fmp_dividend(payload):
 rows=payload if isinstance(payload,list) else payload.get("data",[]) if isinstance(payload,dict) else []
 if not isinstance(rows,list): return None
 today=datetime.now(timezone.utc).date().isoformat()
 candidates=[row for row in rows if isinstance(row,dict) and isinstance(row.get("date"),str) and row["date"]>=today]
 if not candidates: return None
 row=min(candidates,key=lambda item:item["date"])
 return {
  "date":row.get("date"),
  "record_date":row.get("recordDate"),
  "payment_date":row.get("paymentDate"),
  "declaration_date":row.get("declarationDate"),
  "dividend_per_share":_fmp_number(row.get("dividend")),
  "yield":_as_percent(row.get("yield")),
  "frequency":row.get("frequency"),
  "currency":row.get("currency"),
  "source":"Financial Modeling Prep",
 }

def _get_fmp_research(ticker):
 key=os.getenv("FMP_API_KEY","").strip()
 if not key:
  return {},None,{"fundamentals":"NOT_CONFIGURED","dividends":"NOT_CONFIGURED"}
 now=time.time()
 cached=FMP_CACHE.get(ticker)
 if cached and now-cached[0]<FMP_FUNDAMENTALS_TTL_SECONDS:
  return cached[1].get("fundamentals",{}),cached[1].get("next_dividend"),cached[1].get("research_status",{})
 result={"fundamentals":{},"next_dividend":None,"research_status":{"fundamentals":"UNAVAILABLE","dividends":"UNAVAILABLE"}}
 try:
  payload=_fmp_get("ratios",ticker,key)
  ratio_row=payload[0] if isinstance(payload,list) and payload else payload
  result["fundamentals"]=_normalise_fmp_ratio(ratio_row)
  result["research_status"]["fundamentals"]="AVAILABLE" if any(value is not None for value in result["fundamentals"].values() if not isinstance(value,str)) else "EMPTY"
 except urllib.error.HTTPError as exc:
  result["research_status"]["fundamentals"]="PLAN_REQUIRED" if exc.code in (401,403) else "RATE_LIMITED" if exc.code==429 else "UNAVAILABLE"
 except Exception:
  result["research_status"]["fundamentals"]="UNAVAILABLE"
 try:
  dividend_payload=_fmp_get("dividends",ticker,key)
  result["next_dividend"]=_next_fmp_dividend(dividend_payload)
  result["research_status"]["dividends"]="AVAILABLE" if result["next_dividend"] else "NO_UPCOMING_DIVIDEND"
 except urllib.error.HTTPError as exc:
  result["research_status"]["dividends"]="PLAN_REQUIRED" if exc.code in (401,403) else "RATE_LIMITED" if exc.code==429 else "UNAVAILABLE"
 except Exception:
  result["research_status"]["dividends"]="UNAVAILABLE"
 FMP_CACHE[ticker]=(now,result)
 return result["fundamentals"],result["next_dividend"],result["research_status"]

def _chart(ticker):
 """Fetch six months of daily bars; query2 is a fallback for Yahoo edge/rate failures."""
 encoded=urllib.parse.quote(ticker,safe="")
 errors=[]
 raw=None
 for host in ("query1.finance.yahoo.com","query2.finance.yahoo.com"):
  url=f"https://{host}/v8/finance/chart/{encoded}?range=6mo&interval=1d"
  req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0 TradeSight/1.0","Accept":"application/json"})
  try:
   with urllib.request.urlopen(req,timeout=7) as response:
    candidate=json.loads(response.read(1200000).decode())
   if candidate.get("chart",{}).get("result"):
    raw=candidate
    break
   errors.append(f"{host}: no chart result")
  except Exception as exc:
   errors.append(f"{host}: {str(exc)[:100]}")
 if raw is None:
  raise ValueError("Yahoo Finance history unavailable ("+"; ".join(errors)+")")
 items=raw.get("chart",{}).get("result") or []
 x=items[0]; q=x.get("indicators",{}).get("quote",[{}])[0]
 valid=[(int(t),float(c)) for t,c in zip(x.get("timestamp") or [],q.get("close") or []) if t and isinstance(c,(int,float)) and math.isfinite(float(c))]
 if len(valid)<55: raise ValueError("Insufficient daily history (need 55 sessions)")
 closes=[v for _,v in valid]; volumes=[v for v in (q.get("volume") or []) if isinstance(v,(int,float)) and math.isfinite(float(v))]
 last=closes[-1]; s20=sum(closes[-20:])/20; s50=sum(closes[-50:])/50
 diffs=[closes[i]-closes[i-1] for i in range(1,len(closes))][-14:]
 gains=sum(max(v,0) for v in diffs)/14; losses=sum(max(-v,0) for v in diffs)/14
 rsi=100 if losses==0 else 100-100/(1+gains/losses)
 ch20=(last/closes[-21]-1)*100
 score=(30 if last>s20 else 0)+(25 if s20>s50 else 0)+(15 if ch20>0 else 0)+(15 if 45<=rsi<=68 else 0)+(15 if len(volumes)>=20 and volumes[-1]>=sum(volumes[-20:])/20 else 0)
 ts=valid[-1][0]; age=max(0,int((datetime.now(timezone.utc).timestamp()-ts)/86400))
 return {"price":last,"as_of":datetime.fromtimestamp(ts,timezone.utc).isoformat(),"age_days":age,"fresh":age<=5,"sma20":round(s20,4),"sma50":round(s50,4),"rsi14":round(rsi,1),"change20_pct":round(ch20,2),"trend":"BULLISH" if last>s20>s50 else "BEARISH" if last<s20<s50 else "MIXED","technical_score":score,"history_bars":len(valid),"volume":volumes[-1] if volumes else None,"change1d_pct":round((last/closes[-2]-1)*100,2) if len(closes)>1 and closes[-2] else None}
def _jse_all_share():
 """Fallback quote for JSE J203 (FTSE/JSE All Share) from ShareData, sourced from JSE delayed prices."""
 url="https://www.sharedata.co.za/v2/Scripts/Quote_Other.aspx?c=J203"
 req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0 TradeSight/1.0"})
 with urllib.request.urlopen(req,timeout=10) as response: page=response.read(1500000).decode("utf-8","ignore")
 text=re.sub(r"\s+"," ",html.unescape(re.sub(r"<[^>]+>"," ",page)))
 last_match=re.search(r"Last Trade\s+([0-9,]+(?:\.[0-9]+)?)",text,re.I)
 close_match=re.search(r"(?:Close|Last close)\s+([0-9,]+(?:\.[0-9]+)?)",text[last_match.end():] if last_match else "",re.I)
 if not last_match or not close_match: raise ValueError("JSE J203 quote fields unavailable")
 last=float(last_match.group(1).replace(",","")); previous=float(close_match.group(1).replace(",",""))
 if last<=0 or previous<=0: raise ValueError("Invalid JSE J203 quote")
 asof=re.search(r"Latest Intra-Day Data As at\s+([^*]+)",text,re.I)
 return {"name":"FTSE/JSE All Share","symbol":"J203","value":last,"change1d_pct":round((last/previous-1)*100,2),"as_of":asof.group(1).strip() if asof else datetime.now(timezone.utc).isoformat(),"status":"DELAYED","source":"ShareData · JSE delayed quote"}
def _cached_fmp_research(ticker):
 """Return already-cached company research without making upstream requests."""
 cached=FMP_CACHE.get(ticker)
 if cached and time.time()-cached[0]<FMP_FUNDAMENTALS_TTL_SECONDS:
  data=cached[1]
  return data.get("fundamentals",{}),data.get("next_dividend"),data.get("research_status",{})
 status="PENDING" if os.getenv("FMP_API_KEY","").strip() else "NOT_CONFIGURED"
 return {},None,{"fundamentals":status,"dividends":status}


def _research_stock_row(ticker, name):
 """Build the fast technical row; optional company research is loaded separately."""
 q=_chart(ticker)
 fundamentals,next_dividend,research_status=_cached_fmp_research(ticker)
 candidate=q["fresh"] and q["trend"]=="BULLISH" and q["technical_score"]>=70
 q.update({"ticker":ticker,"name":name,"signal":"TECHNICAL WATCH" if candidate else "WAIT / AVOID","holding_horizon":"2–20 trading sessions; review daily" if candidate else "Not assigned","entry":None,"stop_loss":None,"take_profit":None,"fundamentals":fundamentals,"fundamental_status":research_status.get("fundamentals","NOT_CONFIGURED"),"research_coverage":research_coverage(fundamentals,research_status.get("fundamentals")),"fundamentals_updated_at":fundamentals.get("updated_at"),"next_dividend":next_dividend,"dividend_status":research_status.get("dividends","NOT_CONFIGURED"),"reason":"Technical screening only. Company ratios and dividend dates are separate research inputs, not a BUY signal. Verify filings, valuation, exchange liquidity, and a risk-defined entry."})
 return q


def _apply_cached_fmp_research(data):
 """Refresh a technical snapshot with any company data loaded since it was cached."""
 for row in data.get("watchlist",[]):
  fundamentals,next_dividend,status=_cached_fmp_research(row.get("ticker"))
  row.update({
   "fundamentals":fundamentals,
   "fundamental_status":status.get("fundamentals","NOT_CONFIGURED"),
   "research_coverage":research_coverage(fundamentals,status.get("fundamentals")),
   "fundamentals_updated_at":fundamentals.get("updated_at"),
   "next_dividend":next_dividend,
   "dividend_status":status.get("dividends","NOT_CONFIGURED"),
  })
 return data


def _research_benchmark(country, market):
 if country=="ZA":
  try:
   b=_chart(market["benchmark"])
   return {"name":market["benchmark_name"],"symbol":market["benchmark"],"value":b["price"],"change1d_pct":b["change1d_pct"],"as_of":b["as_of"],"status":"LIVE" if b["fresh"] else "STALE","source":"Yahoo Finance"}
  except Exception:
   return _jse_all_share()
 b=_chart(market["benchmark"])
 return {"name":market["benchmark_name"],"symbol":market["benchmark"],"value":b["price"],"change1d_pct":b["change1d_pct"],"as_of":b["as_of"],"status":"LIVE" if b["fresh"] else "STALE","source":"Yahoo Finance"}


def get_stock_intelligence(country="NG",refresh=False):
 country=country.upper()
 if country not in UNIVERSE: raise ValueError("Supported markets: NG, US, GB, CA, ZA, IN, DE, AU")
 now=time.time()
 if not refresh and country in CACHE and now-CACHE[country][0]<900:
  return _apply_cached_fmp_research(CACHE[country][1])
 market=UNIVERSE[country]
 rows_by_ticker={}
 errors=[]
 benchmark=None
 # Each tracked company and the benchmark are fetched independently in parallel.
 # A failed ticker is recorded without blocking successful companies from rendering.
 symbols=list(market["symbols"].items())
 with ThreadPoolExecutor(max_workers=min(8,len(symbols)+1)) as executor:
  futures={executor.submit(_research_stock_row,ticker,name):("stock",ticker) for ticker,name in symbols}
  benchmark_future=executor.submit(_research_benchmark,country,market)
  futures[benchmark_future]=("benchmark",market["benchmark"])
  for future in as_completed(futures):
   kind, identity=futures[future]
   try:
    result=future.result()
    if kind=="stock":
     rows_by_ticker[identity]=result
    else:
     benchmark=result
   except Exception as exc:
    label=identity if kind=="stock" else f"Benchmark: {identity}"
    errors.append({"ticker":label,"error":str(exc)[:180]})
 rows=[rows_by_ticker[ticker] for ticker,_ in symbols if ticker in rows_by_ticker]
 advances=sum(1 for row in rows if (row.get("change20_pct") or 0)>0)
 declines=sum(1 for row in rows if (row.get("change20_pct") or 0)<0)
 unchanged=max(0,len(rows)-advances-declines)
 total_volume=sum(row["volume"] for row in rows if isinstance(row.get("volume"),(int,float)))
 volume_count=sum(1 for row in rows if isinstance(row.get("volume"),(int,float)))
 market_cap_snapshot=WFE_MARKET_CAP.get(country)
 market_cap=(market_cap_snapshot.get("value_millions",market_cap_snapshot.get("value_usd_millions"))*1_000_000) if market_cap_snapshot else None
 market_cap_currency=market_cap_snapshot.get("currency") if market_cap_snapshot else None
 requested=len(market["symbols"]); returned=len(rows)
 watchlist_complete=returned==requested and all(row.get("fresh") is True for row in rows)
 data_status=_coverage_status(requested,rows,benchmark)
 overview={"benchmark":benchmark,"market_cap":market_cap,"market_cap_currency":market_cap_currency,"market_cap_as_of":market_cap_snapshot.get("as_of") if market_cap_snapshot else None,"market_cap_source":market_cap_snapshot.get("source") if market_cap_snapshot else None,"market_cap_exchanges":market_cap_snapshot.get("exchanges") if market_cap_snapshot else None,"market_cap_unit":"full units in the tagged currency","advancers":advances if rows else None,"decliners":declines if rows else None,"unchanged":unchanged if rows else None,"breadth_basis":"Tracked watchlist · 20-session change","volume":total_volume if volume_count else None,"volume_basis":f"Tracked constituents only · {volume_count}/{len(rows)} reported" if rows else None,"market_cap_status":"SNAPSHOT" if market_cap is not None else "UNAVAILABLE"}
 data={"status":data_status,"country":country,"market":market["name"],"flag":market["flag"],"currency":market["currency"],"overview":overview,"provider":"Yahoo Finance daily chart history · indicative/delayed, not an exchange execution feed","research_data":{"fundamentals_provider":"Financial Modeling Prep","fundamentals_status":"AVAILABLE" if any(row.get("fundamental_status")=="AVAILABLE" for row in rows) else "NOT_CONFIGURED" if not os.getenv("FMP_API_KEY","").strip() else "PARTIAL","dividend_status":"AVAILABLE" if any(row.get("dividend_status")=="AVAILABLE" for row in rows) else "NOT_CONFIGURED" if not os.getenv("FMP_API_KEY","").strip() else "PARTIAL"},"updated_at":datetime.now(timezone.utc).isoformat(),"watchlist":rows,"errors":errors,"coverage":{"requested":requested,"returned":returned,"fresh":sum(1 for row in rows if row.get("fresh") is True),"benchmark_status":benchmark.get("status") if benchmark else "OFFLINE","watchlist_complete":watchlist_complete},"capital_range":"₦100,000–₦500,000 (configured user research range; position sizes require broker fees and liquidity)","approach":"Technical screening only; not a buy recommendation.","note":"Indicative delayed data · research only · no broker orders."}
 CACHE[country]=(now,data)
 return data



def get_stock_fundamentals(country="US", refresh=False):
 """Load company ratios/dividend events separately after technical stock rows render."""
 country=country.upper()
 if country not in UNIVERSE:
  raise ValueError("Supported markets: NG, US, GB, CA, ZA, IN, DE, AU")
 symbols=list(UNIVERSE[country]["symbols"].items())
 if not os.getenv("FMP_API_KEY","").strip():
  return {
   "country":country,
   "status":"NOT_CONFIGURED",
   "watchlist":[{
    "ticker":ticker,
    "fundamentals":{},
    "fundamental_status":"NOT_CONFIGURED",
    "research_coverage":research_coverage({}, "NOT_CONFIGURED"),
    "next_dividend":None,
    "dividend_status":"NOT_CONFIGURED",
   } for ticker,_ in symbols],
  }

 def load_one(item):
  ticker,_name=item
  fundamentals,next_dividend,status=_get_fmp_research(ticker)
  return {
   "ticker":ticker,
   "fundamentals":fundamentals,
   "fundamental_status":status.get("fundamentals","UNAVAILABLE"),
   "research_coverage":research_coverage(fundamentals,status.get("fundamentals")),
   "fundamentals_updated_at":fundamentals.get("updated_at"),
   "next_dividend":next_dividend,
   "dividend_status":status.get("dividends","UNAVAILABLE"),
  }

 results={}
 with ThreadPoolExecutor(max_workers=min(8,len(symbols) or 1)) as executor:
  futures={executor.submit(load_one,item):item[0] for item in symbols}
  for future in as_completed(futures):
   ticker=futures[future]
   try:
    results[ticker]=future.result()
   except Exception:
    results[ticker]={
     "ticker":ticker,
     "fundamentals":{},
     "fundamental_status":"UNAVAILABLE",
     "research_coverage":research_coverage({}, "UNAVAILABLE"),
     "next_dividend":None,
     "dividend_status":"UNAVAILABLE",
    }
 rows=[results[ticker] for ticker,_ in symbols if ticker in results]
 available=any(row["fundamental_status"]=="AVAILABLE" for row in rows)
 return {
  "country":country,
  "status":"AVAILABLE" if available else "PARTIAL",
  "watchlist":rows,
 }
