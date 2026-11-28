import type { ReactNode } from "react";
import { ArrowRight, Check, GitFork, Minus, TriangleAlert } from "lucide-react";
import type { Fact } from "./data";
import {
  lookupReceipt, observedFactId, observedLabel, outputIssue, patternNames, patternRationale, replayFileSource,
  studyCases, toolNames, toolRationale, years, type Pattern, type ReplayConfig, type StudyId, type Tools,
} from "./replay";

const patterns = Object.keys(patternNames) as Pattern[];
const tools = Object.keys(toolNames) as Tools[];

export function ReplayControls({ config, change, openPath }: {
  config: ReplayConfig; change: (value: ReplayConfig) => void; openPath: () => void;
}) {
  return <div className="replay-controls" aria-label="패턴 비교">
    <div className="replay-control-heading"><h2><GitFork size={16} /> 공시 결합 조건</h2>
      <a className="text-button" href="?view=patterns">전체 17개 패턴 비교 <ArrowRight size={13} /></a>
      <button className="text-button" type="button" onClick={openPath}>역할과 전달 보기 <ArrowRight size={13} /></button>
    </div>
    <div className="replay-fields">
      <label>패턴 <select aria-label="패턴" value={config.pattern} onChange={event => change({...config, pattern: event.target.value as Pattern})}>
        {patterns.map(id => <option key={id} value={id}>{patternNames[id]}</option>)}
      </select></label>
      {config.pattern === "routed" && <label>검증 도구 <select aria-label="검증 도구" value={config.tools} onChange={event => change({...config, tools: event.target.value as Tools})}>
        {tools.map(id => <option key={id} value={id}>{toolNames[id]}</option>)}
      </select></label>}
      <label className="prior-toggle"><input type="checkbox" checked={config.evidence === "prior_filing"}
        onChange={event => change({...config, evidence: event.target.checked ? "prior_filing" : "provided"})} />
        이전 10-K 포함</label>
    </div>
  </div>;
}

export function ReplayOutcome({ scenario, config, chip }: {
  scenario: StudyId; config: ReplayConfig; chip: (id: string) => ReactNode;
}) {
  const receipt = lookupReceipt(scenario, config);
  return <>
    <div className="replay-outcome" aria-label="기록된 연도별 결과">
      {years.map(year => {
        const result = receipt.criteria[year];
        const Icon = result.score ? Check : TriangleAlert;
        return <div className="replay-year" key={year}>
          <div><span>FY{year}</span><strong>{result.observed?.turns != null ? <>{chip(observedFactId(receipt, year))}회</> : observedLabel(result)}</strong></div>
          <span className={result.score ? "replay-pass" : "replay-fail"}><Icon size={13} />{outputIssue(result)}</span>
        </div>;
      })}
    </div>
    <div className="replay-outcome-note">
      <span>모델 호출 {receipt.calls}회 · FinDER <code>{studyCases[scenario].id}</code></span>
      {receipt.strict ? <span className="replay-pass"><Check size={13} /> 두 해 모두 기준 충족</span> : <span className="replay-fail"><TriangleAlert size={13} /> 검토 필요</span>}
    </div>
    <details className="replay-matrix">
      <summary>같은 근거로 공시 결합 실험의 세 구성 비교</summary>
      <div className="replay-matrix-scroll">
        <table>
          <thead><tr><th scope="col">패턴</th><th scope="col">FY2023</th><th scope="col">FY2024</th><th scope="col">호출</th></tr></thead>
          <tbody>{patterns.map(pattern => {
            const row = lookupReceipt(scenario, {...config, pattern});
            return <tr key={pattern} className={pattern === config.pattern ? "selected-row" : undefined}>
              <th scope="row">{patternNames[pattern]}{pattern === "routed" && <small>{toolNames[config.tools]}</small>}</th>
              {years.map(year => {
                const result = row.criteria[year];
                return <td key={year}><span>{observedLabel(result)}</span><small className={result.score ? "replay-pass" : "replay-fail"}>
                  {result.score ? <Check size={12} /> : <Minus size={12} />}
                  {result.score ? "일치" : "불일치"}
                </small></td>;
              })}
              <td>{row.calls}</td>
            </tr>;
          })}</tbody>
        </table>
      </div>
      <p>Qwen3-14B · 동일한 총 출력 상한. 연도마다 SEC 재계산 값과 필수 인용을 확인했습니다.</p>
    </details>
  </>;
}

export function ReplayFactEvidence({ scenario, fact }: {scenario: StudyId; fact: Fact}) {
  const result = fact.replay;
  if (!result) return null;
  return <div className="replay-citations">
    <p>원문 기준 <strong>{result.expected === null ? "같은 범위의 기초 재고 부족" : `${result.expected.toFixed(2)}회`}</strong></p>
    <p>기록에 붙은 인용</p>
    {result.cited.length === 0 ? <span>없음</span> : <div className="citation-list">{result.cited.map(ref => {
      const filing = replayFileSource(scenario, ref);
      return filing ? <a key={ref} href={filing.url} target="_blank" rel="noreferrer" title={filing.filing}>
        <code>{ref}</code> · {filing.row} ↗
      </a> : <code key={ref}>{ref}</code>;
    })}</div>}
    <p>필수 인용 <code>{result.required.join(" · ") || "해당 없음"}</code></p>
  </div>;
}

export function PatternReason({ config }: {config: ReplayConfig}) {
  const tool = config.pattern === "routed" ? config.tools : "plain";
  return <div className="pattern-reason">
    <strong>왜 이렇게 배정했나요?</strong><p>{patternRationale[config.pattern]}</p>
    <p>{toolRationale[tool]}</p>
  </div>;
}
