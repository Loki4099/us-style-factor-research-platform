import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { usePreparation, resetFrameworkDraft } from "./frameworkPreparation";
import type { FrameworkWorkspace } from "./frameworkState";

export function ResetExperiment({zh, onReset, owned = false}: {zh: boolean; onReset?: (draft: FrameworkWorkspace) => void; owned?: boolean}) {
  const navigate = useNavigate();
  const preparation = usePreparation();
  const [confirming, setConfirming] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [error, setError] = useState("");
  const busy = resetting || !!preparation && ["checking", "submitting"].includes(preparation.status);
  const reset = async () => {
    setResetting(true); setError("");
    try {
      const draft = await resetFrameworkDraft(owned);
      onReset?.(draft);
      setConfirming(false);
      navigate("/research-context");
    } catch (e) { setError(String(e)); }
    finally { setResetting(false); }
  };
  return <section className="framework-actions" aria-label={zh ? "新实验" : "New experiment"}>
    {!confirming ? <button disabled={busy} onClick={() => setConfirming(true)}>{zh ? "重置实验配置" : "Reset experiment configuration"}</button> : <div className="framework-notice">
      <p>{zh ? "清空投资资产、两个策略的因子、模型及实验参数，从资产选择重新开始。已有实验任务、结果和产品保留；后台回测继续运行。" : "Clear investments, both signal chains, models and experiment parameters. Existing tasks, results and products are retained; background runs continue."}</p>
      <button disabled={busy} onClick={reset}>{zh ? "确认重置" : "Confirm reset"}</button>
      <button disabled={resetting} onClick={() => setConfirming(false)}>{zh ? "取消" : "Cancel"}</button>
    </div>}
    {busy && <span role="status">{zh ? "校验、提交或重置进行中，请稍候。" : "Checking, submitting or resetting; please wait."}</span>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
