/**
 * V1 personal trading API compatibility adapter.
 * All account, workspace, setup and trade operations are executed against
 * the app-private IndexedDB store. No personal trading payload is sent to the server.
 */
export {
  localDemoFetch as demoApiFetch,
  fetchLocalAccount,
  saveLocalQuote,
  recordLocalSetup,
  listLocalSetupHistory,
  listLocalTradeHistory,
} from "./localDemoService";
