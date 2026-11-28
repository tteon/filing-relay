use super::*;
use std::io::{BufWriter, Write};

const PATH: Path = Path::FinderEvidence;

fn property(v: &Json) -> Value {
    match v {
        Json::Object(fields) => Value::Map(
            fields
                .iter()
                .map(|(k, v)| (k.clone(), property(v)))
                .collect::<Props>()
                .into(),
        ),
        Json::Array(values) => Value::List(values.iter().map(property).collect::<Vec<_>>().into()),
        Json::Bool(value) => Value::Bool(*value),
        Json::Number(value) => Value::Int(value.as_i64().unwrap()),
        Json::String(value) => string(value),
        Json::Null => Value::Null,
    }
}

fn load(db: &Database, packet: &Json) {
    let mut conn = db.connect().unwrap();
    exec(
        &mut conn,
        "CREATE INDEX question_id IF NOT EXISTS FOR (q:Question) ON (q.id)",
    );
    exec(
        &mut conn,
        "CREATE INDEX passage_id IF NOT EXISTS FOR (p:Passage) ON (p.id)",
    );
    for batch in packet["passages"].as_array().unwrap().chunks(64) {
        let rows: Vec<_> = batch.iter().map(property).collect();
        query(&mut conn, "UNWIND $rows AS row CREATE (p:Passage {id:row.id, tenant:1, sha256:row.sha256, text:row.text})
            WITH p,row UNWIND row.spans AS span CREATE (p)-[:CONTAINS]->(e:Evidence {tenant:1, start:span.start, end:span.end})
            FOREACH (_ IN CASE WHEN span.numeric THEN [1] ELSE [] END | SET e:NumericEvidence)
            FOREACH (_ IN CASE WHEN span.table THEN [1] ELSE [] END | SET e:TableEvidence)
            FOREACH (_ IN CASE WHEN span.table THEN [] ELSE [1] END | SET e:NarrativeEvidence)",
            props([("rows", Value::List(rows.into()))]));
    }
    for batch in packet["questions"].as_array().unwrap().chunks(128) {
        let rows: Vec<_> = batch.iter().map(property).collect();
        query(&mut conn, "UNWIND $rows AS row
            CREATE (q:Question {id:row.id, finder_id:row.finder_id, tenant:1, text:row.question, category:row.category})
            WITH q,row UNWIND row.refs AS ref MATCH (p:Passage {id:ref}) CREATE (q)-[:HAS_REFERENCE]->(p)",
            props([("rows", Value::List(rows.into()))]));
    }
}

fn run_finder(db: &Database, inputs: &[Request], budget: usize) -> Batch {
    db.agent_traversal_batch(PRINCIPAL, inputs, budget, PATH)
        .unwrap()
}

fn oracle(db: &Database, agents: &Agents, n: i64, path: &str) {
    let mut conn = db.connect().unwrap();
    let mut index = BufWriter::new(
        std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(path)
            .unwrap(),
    );
    for (role, label) in FIN_LABELS.iter().enumerate() {
        let cypher = format!("MATCH (q:Question {{tenant:1}})-[:HAS_REFERENCE]->(p:Passage {{tenant:1}}) \
            -[:CONTAINS]->(e:Evidence:{label} {{tenant:1}}) RETURN q.id, id(e), p.id, e.start, e.end");
        let mut expected: HashMap<i64, Vec<_>> = HashMap::new();
        for row in query(&mut conn, &cypher, Props::new()) {
            expected.entry(int(&row[0])).or_default().push((
                int(&row[1]),
                int(&row[2]),
                int(&row[3]),
                int(&row[4]),
            ));
        }
        let ids: Vec<_> = (1..=n).collect();
        for chunk in ids.chunks(128) {
            let items: Vec<_> = chunk
                .iter()
                .map(|&id| request(agents.ready[role], id))
                .collect();
            for (&id, answer) in chunk
                .iter()
                .zip(run_finder(db, &items, DEFAULT_BUDGET).answers)
            {
                let Answer::Rows(mut found) = answer else {
                    panic!("invalid corpus result: {id}, {answer:?}")
                };
                found.sort_unstable();
                let mut rows = expected.remove(&id).unwrap_or_default();
                rows.sort_unstable();
                assert!(rows.iter().map(|r| r.0).eq(found));
                if role == 0 {
                    let source_locations: Vec<_> = rows.iter().map(|r| (r.1, r.2, r.3)).collect();
                    writeln!(
                        index,
                        "{}",
                        json!({"id":id, "source_locations":source_locations})
                    )
                    .unwrap();
                }
            }
        }
        assert!(expected.is_empty());
    }
    index.flush().unwrap();
}

fn sweep(db: &Database, agents: &Agents, n: usize) {
    for repeat in 0..3 {
        let ids: Vec<_> = (0..n).map(|i| (i + repeat * 1249) % n + 1).collect();
        for width in [3, 24, 96] {
            for clustered in [true, false] {
                let inputs: Vec<_> = (0..3 * n)
                    .map(|i| {
                        let (q, role) = if clustered {
                            (i / 3, i % 3)
                        } else {
                            (i % n, i / n)
                        };
                        request(agents.ready[(role + repeat) % 3], ids[q] as i64)
                    })
                    .collect();
                for budget in [192, 65536] {
                    std::hint::black_box(run_finder(db, &inputs[..width], budget));
                    let (independent, reuse) = if repeat % 2 == 0 {
                        (
                            measure(db, &inputs, width, 0, PATH),
                            measure(db, &inputs, width, budget, PATH),
                        )
                    } else {
                        let reuse = measure(db, &inputs, width, budget, PATH);
                        (measure(db, &inputs, width, 0, PATH), reuse)
                    };
                    assert_eq!(independent.snapshot, reuse.snapshot);
                    assert_eq!(independent.answers, reuse.answers);
                    assert_eq!(reuse.stats.suffix_runs, inputs.len() as u64);
                    assert_eq!(reuse.stats.suffix_hops, independent.stats.suffix_hops);
                    assert_eq!(
                        reuse.stats.hits + reuse.stats.prefix_runs,
                        inputs.len() as u64
                    );
                    assert!(reuse.stats.peak_charged_bytes <= budget);
                    println!(
                        "{}",
                        json!({"type":"cell", "repeat":repeat, "width":width, "clustered":clustered,
                        "budget_bytes":budget, "requests_per_arm":inputs.len(), "snapshot":reuse.snapshot,
                        "independent":outcome(&independent), "reuse":outcome(&reuse), "exact_equal":true})
                    );
                }
            }
        }
    }
}

fn contract(db: &Database, agents: &Agents) {
    let ready = agents.ready.map(|task| request(task, 1));
    let initial = run_finder(db, &ready, DEFAULT_BUDGET);
    assert_eq!((initial.stats.prefix_runs, initial.stats.hits), (1, 2));
    let inputs = [
        ready[0],
        request(agents.different_release, 1),
        request(agents.different_scope, 1),
        request(agents.different_principal, 1),
        request(agents.blocked, 1),
        request(agents.cancelled, 1),
    ];
    let others = run_finder(db, &inputs, DEFAULT_BUDGET);
    assert_eq!(others.answers[0], others.answers[1]);
    assert_eq!(
        others.answers[2..],
        [
            Answer::Unavailable,
            Answer::Denied,
            Answer::Held,
            Answer::Held
        ]
    );
    assert_eq!((others.stats.prefix_runs, others.stats.hits), (3, 0));
    let mut conn = db.connect().unwrap();
    exec(
        &mut conn,
        "MATCH (p:Task {id:'pending'}) SET p.state='done'",
    );
    let unblocked = run_finder(db, &[inputs[4]], DEFAULT_BUDGET);
    assert_eq!(unblocked.answers[0], initial.answers[0]);
    assert!(unblocked.snapshot > initial.snapshot);
    exec(&mut conn, "MATCH (m:Memory {id:1}) SET m.state='revoked'");
    let revoked = run_finder(db, &ready, DEFAULT_BUDGET);
    assert_eq!(
        revoked.answers,
        [Answer::Denied, Answer::Denied, Answer::Denied]
    );
    assert_eq!(revoked.stats.prefix_runs, 0);
    assert!(revoked.snapshot > unblocked.snapshot);
    println!(
        "{}",
        json!({"type":"contract","checked":["release","tenant","principal","waiting","cancelled","unblocked","revoked"],
        "snapshots":[initial.snapshot,unblocked.snapshot,revoked.snapshot]})
    );
}

fn persist(packet: &Json, path: &str, evidence_index: &str, n: i64) {
    assert!(!std::path::Path::new(path).exists(), "use a new store path");
    let ready;
    {
        let db = Database::open(path).unwrap();
        ready = ontology(&mut db.connect().unwrap(), FIN_LABELS);
        load(&db, packet);
        query(&mut db.connect().unwrap(), "MATCH (o:Ontology {id:1})
            CREATE (:TraversalRun {dataset_sha256:$source, questions:$n, corpus_role_pairs:$pairs})-[:USES_RELEASE]->(o)",
            props([("source",string(packet["dataset_sha256"].as_str().unwrap())), ("n",Value::Int(n)), ("pairs",Value::Int(3*n))]));
        db.checkpoint().unwrap();
    }
    let reopened = Database::open_read_only(path).unwrap();
    let verify = format!("{evidence_index}.reopened");
    oracle(&reopened, &ready, n, &verify);
    assert_eq!(
        std::fs::read(evidence_index).unwrap(),
        std::fs::read(verify).unwrap()
    );
    println!(
        "{}",
        json!({"type":"persisted","mode":"directory","pairs":3*n,"exact_equal":true})
    );
}

pub fn experiment(packet: &str, evidence_index: &str, store: Option<&str>) {
    let packet: Json = serde_json::from_reader(std::io::BufReader::new(
        std::fs::File::open(packet).unwrap(),
    ))
    .unwrap();
    let n = packet["questions"].as_array().unwrap().len();
    let db = Database::open(":memory:").unwrap();
    let agents = ontology(&mut db.connect().unwrap(), FIN_LABELS);
    load(&db, &packet);
    println!(
        "{}",
        json!({"type":"graph", "questions":n, "passages":packet["passages"].as_array().unwrap().len(),
        "evidence_spans":packet["passages"].as_array().unwrap().iter().map(|p| p["spans"].as_array().unwrap().len()).sum::<usize>(),
        "dataset_sha256":packet["dataset_sha256"]})
    );
    oracle(&db, &agents, n as i64, evidence_index);
    println!(
        "{}",
        json!({"type":"oracle","pairs":3*n,"exact_equal":true})
    );
    sweep(&db, &agents, n);
    contract(&db, &agents);
    if let Some(path) = store {
        persist(&packet, path, evidence_index, n as i64);
    }
    println!("{}", json!({"type":"complete", "questions": n}));
}
