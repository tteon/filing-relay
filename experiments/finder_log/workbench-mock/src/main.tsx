import "@xyflow/react/dist/style.css";
import "./styles.css";
import { lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { ReviewWorkbench } from "./review/ReviewWorkbench";

const ReplayWorkbench = lazy(() => import("./ReplayWorkbench"));
const PatternWorkbench = lazy(() => import("./PatternWorkbench"));
const view = new URLSearchParams(location.search).get("view");
createRoot(document.getElementById("root")!).render(
  <Suspense fallback={<p className="review-loading">FinDER 기록을 여는 중…</p>}>
    {view === "patterns" ? <PatternWorkbench /> : view === "replay" ? <ReplayWorkbench /> : <ReviewWorkbench />}
  </Suspense>,
);
