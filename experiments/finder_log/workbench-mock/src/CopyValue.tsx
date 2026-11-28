import { useState } from "react";
import { Check, Copy } from "lucide-react";

export function CopyValue({ title, value }: {title: string; value: string}) {
  const [status, setStatus] = useState("");
  return <div className="copy-row">
    <div><span>{title}</span><code>{value}</code></div>
    <button type="button" className="icon-button" aria-label={`${title} 복사`} onClick={async () => {
      try { await navigator.clipboard.writeText(value); setStatus("복사됨"); }
      catch { setStatus("클립보드 권한을 확인해 주세요."); }
    }}>{status === "복사됨" ? <Check size={15} /> : <Copy size={15} />}</button>
    {status && <small role="status">{status}</small>}
  </div>;
}
