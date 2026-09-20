import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, ApiClientError } from "../api/client";

export function FrameworkProductPromotion({taskId, resultId, zh, frequencyLabel}: {taskId: string; resultId: string; zh: boolean; frequencyLabel: string}) {
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [substitution, setSubstitution] = useState("");
  const [archiveId, setArchiveId] = useState(() => sessionStorage.getItem("product-retirement-archive") ?? "");
  const [predecessor, setPredecessor] = useState("");
  const archive = useMutation({mutationFn: () => api.verifyProductArchive(archiveId)});
  const oldVersion = archive.data?.versions.find(v => v.product_version_id === predecessor);
  const [confirmed, setConfirmed] = useState(false);
  const client = useQueryClient();
  const promote = useMutation({mutationFn: () => api.promoteFramework(taskId, {
    definition: {product_key: key, display_name: name, description: description || null},
    source_result_id: resultId, user_confirmation: true, substitution_note: substitution || null,
    ...(oldVersion && archive.data ? {predecessor_archive_id: archive.data.archive_id,
      predecessor_archive_sha256: archive.data.archive_sha256,
      predecessor_product_key: oldVersion.product_key, predecessor_version_id: oldVersion.product_version_id} : {}),
  }), onSuccess: () => client.invalidateQueries({queryKey: ["products"]})});
  return <section className="framework-notice"><h2>{zh ? "晋级为产品" : "Promote to product"}</h2>
    <p>{zh ? "保存所选频率组合的配置、完整回测与两档成本证据。晋级后可在产品页启用并运行推荐。" : "Save the selected frequency pair, configuration and complete evidence for both cost profiles. Activate and run recommendations on the product page."} {frequencyLabel}</p>
    <form onSubmit={e => {e.preventDefault(); promote.mutate();}}>
      <label>{zh ? "产品标识" : "Product key"}<input required pattern="[a-z][a-z0-9_-]{2,95}" maxLength={96} value={key} onChange={e => setKey(e.target.value)} disabled={promote.isPending || promote.isSuccess}/></label>
      <small>{zh ? "3–96 位小写字母、数字、下划线或连字符，以字母开头。" : "3–96 lowercase letters, digits, underscores or hyphens; begin with a letter."}</small>
      <label>{zh ? "产品名称" : "Name"}<input required maxLength={240} value={name} onChange={e => setName(e.target.value)} disabled={promote.isPending || promote.isSuccess}/></label>
      <label>{zh ? "产品简介" : "Description"}<textarea maxLength={4000} value={description} onChange={e => setDescription(e.target.value)}/></label>
      <label>{zh ? "因子替代说明（如适用）" : "Factor substitutions, if any"}<textarea maxLength={4000} value={substitution} onChange={e => setSubstitution(e.target.value)} placeholder={zh ? "原因子、替代因子及原因；替代结果不等同于原研究结果。" : "Original factor, replacement and reason."}/></label>
      <details><summary>{zh ? "接续已归档旧产品（重新部署时使用）" : "Continue an archived product"}</summary>
        <label>{zh ? "归档编号" : "Archive ID"}<input value={archiveId} onChange={e => {setArchiveId(e.target.value); setPredecessor(""); archive.reset();}}/></label>
        <button type="button" disabled={!/^[0-9a-f]{64}$/.test(archiveId) || archive.isPending} onClick={() => archive.mutate()}>{zh ? "核验并读取旧版本" : "Verify and load versions"}</button>
        {archive.error && <p role="alert">{String(archive.error)}</p>}
        {archive.data && <label>{zh ? "前驱产品版本" : "Predecessor version"}<select value={predecessor} onChange={e => setPredecessor(e.target.value)}><option value="">{zh ? "不关联旧产品" : "No predecessor"}</option>{archive.data.versions.map(v => <option key={v.product_version_id} value={v.product_version_id}>{v.product_key} · v{v.version_number}</option>)}</select></label>}
      </details>
      <label><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)}/>{zh ? "确认保存这组实验结果与配置" : "Confirm this result and configuration"}</label>
      <button disabled={!confirmed || !name.trim() || promote.isPending || promote.isSuccess}>{promote.isPending ? (zh ? "正在保存产品证据…" : "Saving evidence…") : (zh ? "晋级产品" : "Promote")}</button>
    </form>
    {promote.error && <p role="alert">{promote.error instanceof ApiClientError
      && promote.error.code === "product_promotion_definition_display_metadata_differs"
      ? (zh ? "该产品标识已存在。保存新版本时，请沿用已有产品的名称和简介；修改资料请前往产品设置。"
        : "This product key already exists. Use its current name and description to save a new version; edit metadata in product settings.")
      : String(promote.error)}</p>}
    {promote.data && <p role="status">{zh ? "产品已保存" : "Product saved"} · v{promote.data.version_number} <Link to={`/products/${encodeURIComponent(promote.data.product_key)}`}>{zh ? "查看产品" : "View product"}</Link></p>}
  </section>;
}
