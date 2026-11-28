use std::collections::{BTreeMap, HashMap};
use std::time::Instant;

use relate::agent_traversal::{Answer, Batch, Path, Request, Stats};
use relate::{Connection, Database, Value};
use serde_json::{json, Value as Json};

mod finder;

const LABELS: [&str; 3] = ["Revenue", "OperatingIncome", "Liability"];
const FIN_LABELS: [&str; 3] = ["NumericEvidence", "TableEvidence", "NarrativeEvidence"];
const PRINCIPAL: i64 = 101;
const COMPANIES: i64 = 1024;
const REPORTS: i64 = 48;
const REQUESTS: usize = 8192;
const DEFAULT_BUDGET: usize = 1024 * 1024;

type Props = BTreeMap<String, Value>;

fn props<const N: usize>(entries: [(&str, Value); N]) -> Props {
    entries
        .into_iter()
        .map(|(k, v)| (k.to_owned(), v))
        .collect()
}

fn string(s: &str) -> Value {
    Value::String(s.into())
}

fn int(v: &Value) -> i64 {
    let Value::Int(n) = *v else {
        panic!("expected an integer, got {v:?}")
    };
    n
}

fn query(conn: &mut Connection, cypher: &str, binds: Props) -> Vec<Vec<Value>> {
    conn.query_with_params(cypher, binds)
        .unwrap_or_else(|err| panic!("{cypher}: {err:?}"))
        .rows
}

fn exec(conn: &mut Connection, cypher: &str) {
    query(conn, cypher, Props::new());
}

struct Agents {
    ready: [i64; 3],
    different_release: i64,
    different_scope: i64,
    different_principal: i64,
    blocked: i64,
    cancelled: i64,
}

fn ontology(conn: &mut Connection, labels: [&str; 3]) -> Agents {
    let finder = labels == FIN_LABELS;
    let (subject, object, release, axiom) = if finder {
        (
            "Passage",
            "Evidence",
            "finder-evidence",
            "evidence span is scoped to its reference passage",
        )
    } else {
        (
            "Report",
            "Metric",
            "finance",
            "reported metric belongs to reporting scope",
        )
    };
    exec(
        conn,
        "CREATE INDEX company_id IF NOT EXISTS FOR (c:Company) ON (c.id)",
    );
    query(
        conn,
        "CREATE (s:Session {id:1, principal:101, state:'active'}),
        (s2:Session {id:2, principal:202, state:'active'}),
        (:Memory {id:1, tenant:1, state:'active'}), (:Memory {id:2, tenant:2, state:'active'}),
        (o:Ontology {id:1, version:$first, state:'released'}),
        (o2:Ontology {id:2, version:$second, state:'released'}),
        (m:Class {name:$object}), (r:Class {name:$subject}),
        (p:Property {name:'CONTAINS'})-[:DOMAIN]->(r), (p)-[:RANGE]->(m),
        (a:Axiom {name:$axiom})-[:CONSTRAINS]->(p),
        (o)-[:DECLARES]->(a), (o2)-[:DECLARES]->(a),
        (s)<-[:IN_SESSION]-(:Task {id:'gate', state:'done'}),
        (s2)<-[:IN_SESSION]-(:Task {id:'gate', state:'done'}),
        (s)<-[:IN_SESSION]-(:Task {id:'pending', state:'waiting'})",
        props([
            ("first", string(&format!("{release}-v1"))),
            ("second", string(&format!("{release}-v2"))),
            ("subject", string(subject)),
            ("object", string(object)),
            ("axiom", string(axiom)),
        ]),
    );
    for role in labels {
        query(conn, "MATCH (o:Ontology), (m:Class {name:$object})
            CREATE (o)-[:DECLARES]->(:Class {name:$label, metric_label:$label})-[:SUBCLASS_OF]->(m)",
            props([("label", string(role)), ("object", string(object))]));
    }
    let mut task_for = |role, release, scope, session, state, dependency| {
        let result = query(conn, "MATCH (o:Ontology {id:$release})-[:DECLARES]->(c:Class {metric_label:$role}),
            (m:Memory {id:$scope}), (s:Session {id:$session})<-[:IN_SESSION]-(p:Task {id:$dependency})
            CREATE (a:Agent {role:$role})-[:REQUIRES]->(o), (a)-[:ACCESSES]->(m),
            (a)-[:SPECIALIZES_IN]->(c), (a)-[:DELEGATES]->(t:Task {state:$state}),
            (t)-[:IN_SESSION]->(s), (t)-[:DEPENDS_ON]->(p) RETURN id(t)", props([
                ("role", string(role)), ("release", Value::Int(release)), ("scope", Value::Int(scope)),
                ("session", Value::Int(session)), ("state", string(state)), ("dependency", string(dependency)),
            ]));
        int(&result[0][0])
    };
    Agents {
        ready: labels.map(|role| task_for(role, 1, 1, 1, "ready", "gate")),
        different_release: task_for(labels[0], 2, 1, 1, "ready", "gate"),
        different_scope: task_for(labels[0], 1, 2, 1, "ready", "gate"),
        different_principal: task_for(labels[0], 1, 2, 2, "ready", "gate"),
        blocked: task_for(labels[0], 1, 1, 1, "ready", "pending"),
        cancelled: task_for(labels[0], 1, 1, 1, "cancelled", "gate"),
    }
}

fn load_companies(conn: &mut Connection, rows: Vec<Value>, tenant: i64) {
    query(
        conn,
        "UNWIND $rows AS row CREATE (:Company {id:row.id, name:row.name, tenant:$tenant})",
        props([
            ("rows", Value::List(rows.into())),
            ("tenant", Value::Int(tenant)),
        ]),
    );
}

fn load_reports(conn: &mut Connection, rows: Vec<Value>, tenant: i64) {
    query(conn, "UNWIND $rows AS row MATCH (c:Company {id:row.company, tenant:$tenant})
        CREATE (c)-[:HAS_REPORT]->(r:Report {tenant:$tenant, accession:row.accession, start:row.start,
            end:row.end, source_sha256:row.sha256}),
        (r)-[:CONTAINS]->(:Metric:Revenue {tenant:$tenant, unit:'USD', amount:row.revenue, source_tag:row.revenue_tag}),
        (r)-[:CONTAINS]->(:Metric:OperatingIncome {tenant:$tenant, unit:'USD', amount:row.income, source_tag:row.income_tag}),
        (r)-[:CONTAINS]->(:Metric:Liability {tenant:$tenant, unit:'USD', amount:row.liability, source_tag:row.liability_tag})",
        props([("rows", Value::List(rows.into())), ("tenant", Value::Int(tenant))]));
}

fn company(id: i64, name: &str) -> Value {
    Value::Map(props([("id", Value::Int(id)), ("name", string(name))]).into())
}

fn report(id: i64, accession: &str, start: &str, end: &str, sha: &str, values: [i64; 3]) -> Value {
    Value::Map(
        props([
            ("company", Value::Int(id)),
            ("accession", string(accession)),
            ("start", string(start)),
            ("end", string(end)),
            ("sha256", string(sha)),
            ("revenue", Value::Int(values[0])),
            ("income", Value::Int(values[1])),
            ("liability", Value::Int(values[2])),
        ])
        .into(),
    )
}

fn add_tags(row: Value, tags: &Json) -> Value {
    let Value::Map(values) = row else {
        unreachable!()
    };
    let mut values = (*values).clone();
    for (i, name) in ["revenue_tag", "income_tag", "liability_tag"]
        .into_iter()
        .enumerate()
    {
        values.insert(name.into(), string(tags[i].as_str().unwrap()));
    }
    Value::Map(values.into())
}

fn synthetic(conn: &mut Connection) -> Vec<i64> {
    let ids: Vec<_> = (1..=COMPANIES).collect();
    load_companies(
        conn,
        ids.iter().map(|&id| company(id, "Synthetic")).collect(),
        1,
    );
    for group in ids.chunks(16) {
        let rows = group
            .iter()
            .flat_map(|&id| {
                (0..REPORTS).map(move |i| {
                    let amount = id * 1000 + i;
                    report(id, "generated", "", "", "", [amount, -amount, amount * 2])
                })
            })
            .collect();
        load_reports(conn, rows, 1);
    }
    ids
}

fn sec(conn: &mut Connection, path: &str) -> (Vec<i64>, usize) {
    let file: Json = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let rows = file.as_array().unwrap();
    let str_field = |row: &Json, name: &str| row[name].as_str().unwrap().to_owned();
    let mut companies = BTreeMap::new();
    let reports = rows
        .iter()
        .map(|row| {
            let id = row["company"].as_str().unwrap().parse().unwrap();
            companies.insert(id, str_field(row, "issuer"));
            let values = std::array::from_fn(|i| row["values"][i].as_i64().unwrap());
            add_tags(
                report(
                    id,
                    &str_field(row, "accession"),
                    &str_field(row, "start"),
                    &str_field(row, "end"),
                    &str_field(row, "sha256"),
                    values,
                ),
                &row["tags"],
            )
        })
        .collect();
    load_companies(
        conn,
        companies
            .iter()
            .map(|(&id, name)| company(id, name))
            .collect(),
        1,
    );
    load_reports(conn, reports, 1);
    for (i, label) in LABELS.iter().enumerate() {
        let cypher = format!(
            "MATCH (c:Company)-[:HAS_REPORT]->(r:Report)-[:CONTAINS]->(m:Metric:{label}) \
            RETURN c.id, r.accession, r.end, r.source_sha256, m.amount, m.unit, m.source_tag"
        );
        let actual = query(conn, &cypher, Props::new());
        assert_eq!(actual.len(), rows.len());
        for row in rows {
            let expected = vec![
                Value::Int(row["company"].as_str().unwrap().parse().unwrap()),
                string(row["accession"].as_str().unwrap()),
                string(row["end"].as_str().unwrap()),
                string(row["sha256"].as_str().unwrap()),
                Value::Int(row["values"][i].as_i64().unwrap()),
                string("USD"),
                string(row["tags"][i].as_str().unwrap()),
            ];
            assert_eq!(actual.iter().filter(|r| **r == expected).count(), 1);
        }
    }
    (companies.keys().copied().collect(), rows.len())
}

fn request(task: i64, anchor: i64) -> Request {
    Request { task, anchor }
}

fn run(db: &Database, items: &[Request], budget: usize) -> Batch {
    db.agent_traversal_batch(PRINCIPAL, items, budget, Path::CompanyReport)
        .unwrap()
}

fn oracle(db: &Database, conn: &mut Connection, agents: &Agents, companies: &[i64]) {
    for (i, label) in LABELS.iter().enumerate() {
        let cypher = format!(
            "MATCH (c:Company {{tenant:1}})-[:HAS_REPORT]->(r:Report {{tenant:1}})\
            -[:CONTAINS]->(m:Metric:{label} {{tenant:1}}) RETURN c.id, id(m)"
        );
        let mut expected: HashMap<i64, Vec<i64>> = HashMap::new();
        for row in query(conn, &cypher, Props::new()) {
            expected.entry(int(&row[0])).or_default().push(int(&row[1]));
        }
        for chunk in companies.chunks(128) {
            let inputs: Vec<_> = chunk.iter().map(|&c| request(agents.ready[i], c)).collect();
            for (&c, found) in chunk.iter().zip(run(db, &inputs, DEFAULT_BUDGET).answers) {
                let Answer::Rows(mut ids) = found else {
                    panic!("invalid result for {c}: {found:?}")
                };
                ids.sort_unstable();
                let mut rows = expected.remove(&c).unwrap_or_default();
                rows.sort_unstable();
                assert_eq!(rows, ids, "different result for {c} {label}");
            }
        }
        assert!(expected.is_empty());
    }
}

fn contract(db: &Database, conn: &mut Connection, agents: &Agents, id: i64) {
    let ready = agents.ready.map(|task| request(task, id));
    let independent = run(db, &ready, 0);
    let shared = run(db, &ready, DEFAULT_BUDGET);
    assert_eq!(independent.answers, shared.answers);
    assert_eq!(
        (
            independent.stats.prefix_runs,
            shared.stats.prefix_runs,
            shared.stats.hits
        ),
        (3, 1, 2)
    );
    let Answer::Rows(initial_rows) = &shared.answers[0] else {
        panic!("missing initial rows")
    };
    let report_count = initial_rows.len();
    let others = [
        ready[0],
        request(agents.different_release, id),
        request(agents.different_scope, id),
        request(agents.different_principal, id),
        request(agents.blocked, id),
        request(agents.cancelled, id),
    ];
    let guards = run(db, &others, DEFAULT_BUDGET);
    assert_eq!(guards.answers[0], guards.answers[1]);
    assert_eq!(
        guards.answers[2..],
        [
            Answer::Unavailable,
            Answer::Denied,
            Answer::Held,
            Answer::Held
        ]
    );
    assert_eq!(
        (
            guards.stats.hits,
            guards.stats.prefix_runs,
            guards.stats.suffix_runs
        ),
        (0, 3, 2)
    );
    let tiny = run(db, &ready, 1);
    assert_eq!(tiny.answers, shared.answers);
    assert_eq!(
        (tiny.stats.oversized, tiny.stats.peak_charged_bytes),
        (3, 0)
    );
    load_companies(conn, vec![company(id, "Other access scope")], 2);
    load_reports(
        conn,
        vec![report(id, "guard", "", "", "", [998, 998, 998])],
        2,
    );
    let isolated = run(db, &others[..3], DEFAULT_BUDGET);
    assert_eq!(isolated.stats.prefix_runs, 3);
    assert_eq!(isolated.stats.hits, 0);
    let Answer::Rows(other_rows) = &isolated.answers[2] else {
        panic!("missing scoped row")
    };
    assert_eq!(other_rows.len(), 1);
    assert!(!initial_rows.contains(&other_rows[0]));
    query(
        conn,
        "MATCH (c:Company {id:$id, tenant:1})-[:HAS_REPORT]->(r:Report) WITH c,r LIMIT 1
        CREATE (c)-[:HAS_REPORT]->(r), (c)-[:HAS_REPORT]->(:Report {tenant:2})
        -[:CONTAINS]->(:Metric:Revenue {tenant:2, amount:999}),
        (r)-[:CONTAINS]->(:Metric:Revenue {tenant:2, amount:999})",
        props([("id", Value::Int(id))]),
    );
    let fresh = run(db, &ready, DEFAULT_BUDGET);
    assert!(fresh.snapshot > shared.snapshot);
    assert_eq!(fresh.stats.prefix_hops, report_count as u64 + 2);
    for answer in &fresh.answers {
        let Answer::Rows(rows) = answer else {
            panic!("missing rows")
        };
        assert_eq!(rows.len(), report_count + 1);
        let mut unique = rows.clone();
        unique.sort_unstable();
        unique.dedup();
        assert_eq!(unique.len(), report_count);
    }
    exec(conn, "MATCH (m:Memory {id:1}) SET m.state='revoked'");
    let revoked = run(db, &ready, DEFAULT_BUDGET);
    assert!(revoked.snapshot > fresh.snapshot);
    assert_eq!(
        revoked.answers,
        [Answer::Denied, Answer::Denied, Answer::Denied]
    );
    assert_eq!(
        (revoked.stats.prefix_runs, revoked.stats.suffix_runs),
        (0, 0)
    );
    exec(conn, "MATCH (m:Memory {id:1}) SET m.state='active'");
    exec(conn, "MATCH (p:Task {id:'pending'}) SET p.state='done'");
    let unblocked = run(db, &[request(agents.blocked, id)], DEFAULT_BUDGET);
    assert!(unblocked.snapshot > revoked.snapshot);
    assert_eq!(
        unblocked.answers,
        [fresh.answers.into_iter().next().unwrap()]
    );
    println!(
        "{}",
        json!({"type":"contract", "generation_advance":[shared.snapshot, fresh.snapshot, revoked.snapshot],
        "report_edges":[independent.stats.prefix_hops, shared.stats.prefix_hops],
        "admission":["ready", "release_miss", "different_scope", "wrong_principal", "blocked", "cancelled"],
        "oversized":tiny.stats.oversized, "duplicate_and_cross_scope_probe":"pass", "revocation":"pass", "dependency_unblocked":"pass"})
    );
}

fn add(total: &mut Stats, s: &Stats) {
    total.hits += s.hits;
    total.prefix_runs += s.prefix_runs;
    total.prefix_hops += s.prefix_hops;
    total.suffix_runs += s.suffix_runs;
    total.suffix_hops += s.suffix_hops;
    total.evictions += s.evictions;
    total.oversized += s.oversized;
    total.peak_charged_bytes = total.peak_charged_bytes.max(s.peak_charged_bytes);
}

fn percentile(values: &[u64], numerator: usize) -> u64 {
    values[(values.len() * numerator).div_ceil(100) - 1]
}

struct Measurement {
    snapshot: u64,
    answers: Vec<Answer>,
    stats: Stats,
    ns: Vec<u64>,
}

fn measure(
    db: &Database,
    inputs: &[Request],
    width: usize,
    budget: usize,
    path: Path,
) -> Measurement {
    let mut total = Stats::default();
    let mut times = Vec::new();
    let mut answers = Vec::with_capacity(inputs.len());
    let mut snapshot = None;
    for batch in inputs.chunks(width) {
        let start = Instant::now();
        let result = db
            .agent_traversal_batch(PRINCIPAL, batch, budget, path)
            .unwrap();
        times.push(start.elapsed().as_nanos() as u64);
        assert_eq!(*snapshot.get_or_insert(result.snapshot), result.snapshot);
        add(&mut total, &result.stats);
        answers.extend(result.answers);
    }
    times.sort_unstable();
    Measurement {
        snapshot: snapshot.unwrap(),
        answers,
        stats: total,
        ns: times,
    }
}

fn outcome(m: &Measurement) -> Json {
    let s = &m.stats;
    json!({"p50_batch_ns":percentile(&m.ns,50), "p95_batch_ns":percentile(&m.ns,95),
        "sum_batch_ns":m.ns.iter().sum::<u64>(), "prefix_runs":s.prefix_runs, "prefix_hops":s.prefix_hops,
        "suffix_runs":s.suffix_runs, "suffix_hops":s.suffix_hops, "hits":s.hits,
        "evictions":s.evictions, "oversized":s.oversized, "peak_charged_bytes":s.peak_charged_bytes})
}

fn sweep(db: &Database, agents: &Agents, companies: &[i64], sec_mode: bool) {
    let widths: &[usize] = if sec_mode {
        &[8, 32, 128]
    } else {
        &[1, 8, 32, 128]
    };
    let profiles: &[&str] = if sec_mode {
        &["all-shared", "mixed"]
    } else {
        &["all-shared", "mixed", "distinct"]
    };
    let requested = if sec_mode { 4096 } else { REQUESTS };
    for repeat in 0..3 {
        for &width in widths {
            for &profile in profiles {
                let inputs: Vec<_> = (0..requested)
                    .map(|j| {
                        let base = (j / width) * 17 + repeat * 31;
                        let offset = match profile {
                            "all-shared" => 0,
                            "mixed" => (j % width) % width.div_ceil(4),
                            _ => j % width,
                        };
                        request(
                            agents.ready[(j + repeat) % 3],
                            companies[(base + offset) % companies.len()],
                        )
                    })
                    .collect();
                let tight = if sec_mode { 256 } else { 2048 };
                for budget in [tight, DEFAULT_BUDGET] {
                    std::hint::black_box(run(db, &inputs[..width], budget));
                    let (baseline, reuse) = if repeat % 2 == 0 {
                        (
                            measure(db, &inputs, width, 0, Path::CompanyReport),
                            measure(db, &inputs, width, budget, Path::CompanyReport),
                        )
                    } else {
                        let reuse = measure(db, &inputs, width, budget, Path::CompanyReport);
                        (measure(db, &inputs, width, 0, Path::CompanyReport), reuse)
                    };
                    assert_eq!(baseline.snapshot, reuse.snapshot);
                    assert_eq!(baseline.answers, reuse.answers);
                    assert_eq!(reuse.stats.suffix_hops, baseline.stats.suffix_hops);
                    assert_eq!(reuse.stats.suffix_runs, requested as u64);
                    assert_eq!(reuse.stats.prefix_runs + reuse.stats.hits, requested as u64);
                    assert!(reuse.stats.prefix_hops <= baseline.stats.prefix_hops);
                    assert!(reuse.stats.peak_charged_bytes <= budget);
                    println!(
                        "{}",
                        json!({"type":"cell", "repeat":repeat, "width":width, "profile":profile,
                        "budget_bytes":budget, "requests_per_arm":requested, "snapshot":reuse.snapshot,
                        "independent":outcome(&baseline), "reuse":outcome(&reuse), "exact_equal":true})
                    );
                }
            }
        }
    }
}

fn parallel_cohorts(db: &Database, agents: &Agents, companies: &[i64]) {
    let checked: usize = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..8)
            .map(|worker| {
                scope.spawn(move || {
                    for j in 0..64 {
                        let company = companies[(worker + j) % companies.len()];
                        let input: Vec<_> = (0..32)
                            .map(|i| request(agents.ready[i % 3], company))
                            .collect();
                        let off = run(db, &input, 0);
                        let on = run(db, &input, DEFAULT_BUDGET);
                        assert_eq!(off.snapshot, on.snapshot);
                        assert_eq!(off.answers, on.answers);
                        assert_eq!(on.stats.hits, 31);
                    }
                    64 * 32
                })
            })
            .collect();
        handles
            .into_iter()
            .map(|thread| thread.join().unwrap())
            .sum()
    });
    println!(
        "{}",
        json!({"type":"parallel", "threads":8, "requests_per_arm":checked, "exact_equal":true})
    );
}

fn inspect_demo(path: &str) {
    let db = Database::open_read_only(path).unwrap();
    let mut conn = db.connect().unwrap();
    let keys = query(
        &mut conn,
        "MATCH (a:Agent)-[:DELEGATES]->(t:Task) RETURN a.role, id(t) ORDER BY a.role",
        Props::new(),
    );
    let requests: Vec<_> = keys.iter().map(|row| request(int(&row[1]), 1)).collect();
    let independent = run(&db, &requests, 0);
    let reuse = run(&db, &requests, DEFAULT_BUDGET);
    assert_eq!(independent.answers, reuse.answers);
    assert_eq!(
        (independent.stats.prefix_runs, reuse.stats.prefix_runs),
        (3, 1)
    );
    let by_role: BTreeMap<_, _> = keys
        .iter()
        .zip(reuse.answers)
        .map(|(row, result)| {
            let Value::String(role) = &row[0] else {
                panic!("missing role")
            };
            let Answer::Rows(ids) = result else {
                panic!("unable to read demo facts")
            };
            (role.to_string(), ids)
        })
        .collect();
    assert_eq!(by_role.len(), 3);
    println!(
        "{}",
        json!({"prefix_runs":[3,1], "hits":reuse.stats.hits, "same_rows":true, "metric_ids":by_role})
    );
}

fn export_demo(path: &str) {
    assert!(
        !std::path::Path::new(path).exists(),
        "use a fresh demo store path"
    );
    {
        let db = Database::open(path).unwrap();
        let mut conn = db.connect().unwrap();
        ontology(&mut conn, LABELS);
        exec(
            &mut conn,
            "MATCH (:Agent)-[d:DELEGATES]->(t:Task) WHERE t.state='cancelled'
            OR EXISTS { MATCH (t)-[:DEPENDS_ON]->(:Task {state:'waiting'}) } DELETE d",
        );
        exec(&mut conn, "MATCH (a:Agent)-[d:DELEGATES]->(:Task) WHERE EXISTS {
            MATCH (a)-[:REQUIRES]->(:Ontology {id:2}) } OR EXISTS { MATCH (a)-[:ACCESSES]->(:Memory {id:2}) } DELETE d");
        load_companies(&mut conn, vec![company(1, "Synthetic demo issuer")], 1);
        load_reports(
            &mut conn,
            vec![
                report(1, "demo-1", "", "", "", [100, 25, 45]),
                report(1, "demo-2", "", "", "", [110, 30, 40]),
            ],
            1,
        );
        db.checkpoint().unwrap();
    }
    inspect_demo(path);
}

fn main() {
    let args: Vec<_> = std::env::args().collect();
    match args.get(1).map(String::as_str) {
        Some("finder") => return finder::experiment(&args[2], &args[3], args.get(4).map(String::as_str)),
        Some("export-demo") => return export_demo(&args[2]),
        Some("inspect-demo") => return inspect_demo(&args[2]),
        Some("sec" | "synthetic") => {}
        _ => panic!("usage: agent-traversal-bench synthetic | sec <fixture> | export-demo <store.rl> | inspect-demo <store.rl>"),
    }
    let sec_mode = args.get(1).is_some_and(|mode| mode == "sec");
    let db = Database::open(":memory:").unwrap();
    let mut conn = db.connect().unwrap();
    let agents = ontology(&mut conn, LABELS);
    let (companies, reports) = if sec_mode {
        sec(&mut conn, &args[2])
    } else {
        (synthetic(&mut conn), (COMPANIES * REPORTS) as usize)
    };
    println!(
        "{}",
        json!({"type":"graph", "companies":companies.len(), "reports":reports, "metrics":reports*3,
        "mode":"memory", "source":if sec_mode {"SEC 10-K Company Facts"} else {"synthetic"}})
    );
    oracle(&db, &mut conn, &agents, &companies);
    println!(
        "{}",
        json!({"type":"oracle", "role_company_pairs":companies.len()*3, "exact_equal":true})
    );
    sweep(&db, &agents, &companies, sec_mode);
    parallel_cohorts(&db, &agents, &companies);
    let id = companies[0];
    contract(&db, &mut conn, &agents, id);
    oracle(&db, &mut conn, &agents, &companies);
    println!(
        "{}",
        json!({"type":"complete", "role_company_pairs_rechecked":companies.len()*3})
    );
}
