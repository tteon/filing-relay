//! Research-only native two-hop retrieval for delegated agent tasks.

use std::collections::{BTreeMap, HashMap};
use std::convert::Infallible;
use std::mem::size_of;

use relate_core::{NodeId, Result, Value};
use relate_ir::Direction;

use crate::Graph;

#[derive(Clone, Copy, Debug)]
pub struct Request {
    pub task: NodeId,
    pub anchor: i64,
}

#[derive(Clone, Copy)]
pub enum Path {
    CompanyReport,
    FinderEvidence,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Answer {
    Denied,
    Held,
    Unavailable,
    Rows(Vec<NodeId>),
}

#[derive(Debug, Default)]
pub struct Stats {
    pub hits: u64,
    pub prefix_runs: u64,
    pub prefix_hops: u64,
    pub suffix_hops: u64,
    pub suffix_runs: u64,
    pub evictions: u64,
    pub oversized: u64,
    pub peak_charged_bytes: usize,
}

#[derive(Debug)]
pub struct Batch {
    pub snapshot: u64,
    pub answers: Vec<Answer>,
    pub stats: Stats,
}

/// Entries are confined to one graph, one physical prefix, and one pinned
/// read batch. The dynamic part covers the full prefix parameter and grant.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
struct PrefixKey {
    anchor: i64,
    memory: NodeId,
    tenant: i64,
    release: NodeId,
}

struct Entry {
    reports: Box<[NodeId]>,
    last_use: usize,
    charge: usize,
}

struct Workspace {
    entries: HashMap<PrefixKey, Entry>,
    bytes: usize,
    budget: usize,
}

impl Workspace {
    fn insert(&mut self, key: PrefixKey, reports: Box<[NodeId]>, now: usize, stats: &mut Stats) {
        // An accounting budget for retained payload plus a fixed per-key
        // allowance. Transient walk scratch and output rows are separate.
        const PER_ENTRY: usize = 128;
        let charge = size_of::<PrefixKey>() + PER_ENTRY + std::mem::size_of_val(&*reports);
        if charge > self.budget {
            stats.oversized += 1;
            return;
        }
        while self.bytes > self.budget - charge {
            let oldest = self.entries.iter().min_by_key(|(_, entry)| entry.last_use);
            let oldest = *oldest
                .expect("bytes are charged only to occupied entries")
                .0;
            self.bytes -= self.entries.remove(&oldest).unwrap().charge;
            stats.evictions += 1;
        }
        self.bytes += charge;
        stats.peak_charged_bytes = stats.peak_charged_bytes.max(self.bytes);
        self.entries.insert(
            key,
            Entry {
                reports,
                last_use: now,
                charge,
            },
        );
    }
}

struct Reader<'a> {
    graph: &'a Graph,
    ts: u64,
    path: Path,
}

impl Reader<'_> {
    fn visit(&self, from: NodeId, edge: &str, dir: Direction, mut f: impl FnMut(NodeId)) {
        let types = self.graph.rel_types(&[edge]);
        self.graph
            .try_for_each_hop_resolved_at(from, dir, self.ts, &types, |_, peer| {
                f(peer);
                Ok::<(), Infallible>(())
            })
            .expect("infallible visitor");
    }

    fn one(&self, from: NodeId, edge: &str, dir: Direction) -> Option<NodeId> {
        let mut peer = None;
        let mut ambiguous = false;
        self.visit(from, edge, dir, |next| {
            ambiguous |= peer.replace(next).is_some();
        });
        if ambiguous {
            None
        } else {
            peer
        }
    }

    fn has_label(&self, node: NodeId, label_id: Option<u32>) -> bool {
        label_id.is_some_and(|id| self.graph.node_has_label_id_at(node, self.ts, id) == Some(true))
    }

    fn property(&self, node: NodeId, key: &str) -> Option<Value> {
        self.graph.node_prop_at(node, self.ts, key)
    }

    fn has_state(&self, node: NodeId, state: &str) -> bool {
        matches!(self.property(node, "state"), Some(Value::String(s)) if s.as_ref() == state)
    }

    fn named(&self, node: NodeId, label: &str) -> bool {
        self.has_label(node, self.graph.label_id(label))
    }

    fn admit(&self, principal: i64, req: Request) -> std::result::Result<(PrefixKey, u32), Answer> {
        use Direction::{Incoming, Outgoing};
        if !self.named(req.task, "Task") {
            return Err(Answer::Denied);
        }
        let agent = self
            .one(req.task, "DELEGATES", Incoming)
            .ok_or(Answer::Denied)?;
        let session = self
            .one(req.task, "IN_SESSION", Outgoing)
            .ok_or(Answer::Denied)?;
        if !self.named(agent, "Agent")
            || !self.named(session, "Session")
            || self.property(session, "principal") != Some(Value::Int(principal))
        {
            return Err(Answer::Denied);
        }
        let memory = self
            .one(agent, "ACCESSES", Outgoing)
            .ok_or(Answer::Denied)?;
        let release = self
            .one(agent, "REQUIRES", Outgoing)
            .ok_or(Answer::Denied)?;
        if !self.named(memory, "Memory")
            || !self.named(release, "Ontology")
            || !self.has_state(memory, "active")
            || !self.has_state(release, "released")
        {
            return Err(Answer::Denied);
        }
        let Some(Value::Int(tenant)) = self.property(memory, "tenant") else {
            return Err(Answer::Denied);
        };
        let class = self
            .one(agent, "SPECIALIZES_IN", Outgoing)
            .ok_or(Answer::Denied)?;
        let mut declared = false;
        self.visit(release, "DECLARES", Outgoing, |id| declared |= id == class);
        if !self.named(class, "Class") || !declared {
            return Err(Answer::Denied);
        }
        let Some(Value::String(label)) = self.property(class, "metric_label") else {
            return Err(Answer::Denied);
        };
        let label = self.graph.label_id(label.as_ref()).ok_or(Answer::Denied)?;
        let mut ready = self.has_state(session, "active") && self.has_state(req.task, "ready");
        self.visit(req.task, "DEPENDS_ON", Outgoing, |parent| {
            ready &= self.named(parent, "Task")
                && self.one(parent, "IN_SESSION", Outgoing) == Some(session)
                && self.has_state(parent, "done");
        });
        if !ready {
            return Err(Answer::Held);
        }
        Ok((
            PrefixKey {
                anchor: req.anchor,
                memory,
                tenant,
                release,
            },
            label,
        ))
    }

    fn prefix(&self, key: PrefixKey, stats: &mut Stats) -> Option<Box<[NodeId]>> {
        stats.prefix_runs += 1;
        let (anchor_label, edge, target_label) = match self.path {
            Path::CompanyReport => ("Company", "HAS_REPORT", "Report"),
            Path::FinderEvidence => ("Question", "HAS_REFERENCE", "Passage"),
        };
        let props = BTreeMap::from([("id".into(), Value::Int(key.anchor))]);
        let scope = Some(Value::Int(key.tenant));
        let ids = self
            .graph
            .lookup_nodes_at(&[anchor_label.into()], &props, self.ts)?;
        let mut authorized = ids.into_iter().filter(|&node| {
            self.property(node, "id") == Some(Value::Int(key.anchor))
                && self.property(node, "tenant") == scope
        });
        let anchor = authorized.next()?;
        if authorized.next().is_some() {
            return None;
        }
        let target_label = self.graph.label_id(target_label);
        let mut reports = Vec::new();
        self.visit(anchor, edge, Direction::Outgoing, |report| {
            stats.prefix_hops += 1;
            if self.has_label(report, target_label) && self.property(report, "tenant") == scope {
                // Preserve path multiplicity from parallel relationships.
                reports.push(report);
            }
        });
        Some(reports.into_boxed_slice())
    }

    fn suffix(&self, reports: &[NodeId], tenant: i64, label: u32, stats: &mut Stats) -> Answer {
        stats.suffix_runs += 1;
        let mut rows = Vec::new();
        let metric_label = self.graph.label_id(match self.path {
            Path::CompanyReport => "Metric",
            Path::FinderEvidence => "Evidence",
        });
        for &report in reports {
            self.visit(report, "CONTAINS", Direction::Outgoing, |metric| {
                stats.suffix_hops += 1;
                if self.has_label(metric, Some(label))
                    && self.has_label(metric, metric_label)
                    && self.property(metric, "tenant") == Some(Value::Int(tenant))
                {
                    rows.push(metric);
                }
            });
        }
        Answer::Rows(rows)
    }
}

impl Graph {
    /// Run a ready cohort on one Relate MVCC snapshot. A zero budget runs
    /// the same native operators independently with the same admission.
    /// The embedded host supplies an authenticated principal and owns writes
    /// to the governance nodes. This is an experimental read-only operator.
    pub fn agent_traversal_batch(
        &self,
        principal: i64,
        requests: &[Request],
        budget: usize,
        path: Path,
    ) -> Result<Batch> {
        let pin = self.pin_now()?;
        let reader = Reader {
            graph: self,
            ts: pin.ts(),
            path,
        };
        let mut workspace = Workspace {
            entries: HashMap::new(),
            bytes: 0,
            budget,
        };
        let mut stats = Stats::default();
        let mut answers = Vec::with_capacity(requests.len());
        for (now, &request) in requests.iter().enumerate() {
            let (key, label) = match reader.admit(principal, request) {
                Ok(admission) => admission,
                Err(outcome) => {
                    answers.push(outcome);
                    continue;
                }
            };
            if let Some(existing) = workspace.entries.get_mut(&key) {
                stats.hits += 1;
                existing.last_use = now;
                answers.push(reader.suffix(&existing.reports, key.tenant, label, &mut stats));
            } else if let Some(reports) = reader.prefix(key, &mut stats) {
                answers.push(reader.suffix(&reports, key.tenant, label, &mut stats));
                if budget > 0 {
                    workspace.insert(key, reports, now, &mut stats);
                }
            } else {
                answers.push(Answer::Unavailable);
            }
        }
        Ok(Batch {
            snapshot: pin.ts(),
            answers,
            stats,
        })
    }
}
