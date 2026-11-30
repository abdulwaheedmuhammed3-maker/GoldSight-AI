import { useEffect, useState } from "react";
import type { InstrumentQuoteState } from "./types";
import { quoteStore } from "./runtime";
export function useCanonicalQuote(symbol:string):InstrumentQuoteState{
 const [state,setState]=useState<InstrumentQuoteState>(()=>quoteStore.getSnapshot(symbol));
 useEffect(()=>quoteStore.subscribe(symbol,setState),[symbol]);
 return state;
}
