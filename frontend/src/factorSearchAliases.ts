const ALIASES: Record<string, readonly string[]> = {
  "xs.XS003_MOM_12_7": ["12-7mom", "12_7mom", "12 7 momentum"],
  "context.RSP_SPY_REL_LOGRET_63": ["rsp/spy", "esp/spy", "rsp spy", "relative strength"],
  "context.MKT_LOG_RV21": ["mkt log rv21", "market log volatility"],
};

export function factorSearchAliases(definitionId: string): readonly string[] {
  return ALIASES[definitionId] ?? [];
}
