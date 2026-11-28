"""Single-owner Relate registry. Revisions are immutable and heads can retire."""

import json

import relate

from context import digest, dumps


class Registry:
    def __init__(self, path):
        self.conn = relate.connect(str(path))
        self.conn.autocommit = False

    def close(self):
        self.conn.close()

    def read(self, binding, revision=None):
        if revision is None:
            row = self.conn.execute(
                "MATCH (:AgentBinding {name:$binding})-[:HEAD]->(r:Revision) "
                "RETURN r.envelope AS envelope, r.active AS active",
                {"binding": binding},
            ).fetchone()
        else:
            row = self.conn.execute(
                "MATCH (:AgentBinding {name:$binding})-[:HAS_REVISION]->(r:Revision {seq:$seq}) "
                "RETURN r.envelope AS envelope, r.active AS active",
                {"binding": binding, "seq": revision},
            ).fetchone()
        return (json.loads(row["envelope"]), row["active"]) if row is not None else None

    def change(self, binding, expected, package=None):
        """Create at 0, replace at a live revision, retire with package=None."""
        try:
            old = self.read(binding)
            if expected != (old[0]["revision"] if old else 0) or (old and not old[1]):
                raise ValueError("stale or retired binding")
            if package is None and old is None:
                raise ValueError("missing binding")
            if package is not None and package["category"] != binding:
                raise ValueError("wrong category")
            active = package is not None
            pinned_package = package if active else old[0]["package"]
            envelope = {
                "binding": binding,
                "revision": expected + 1,
                "package_hash": digest(pinned_package),
                "package": pinned_package,
            }
            params = {
                "binding": binding, "seq": expected + 1, "active": active,
                "envelope": dumps(envelope),
                "op": "delete" if not active else "update" if old else "create",
            }
            if old is None:
                self.conn.execute("CREATE (:AgentBinding {name:$binding})", params)
            else:
                self.conn.execute(
                    "MATCH (:AgentBinding {name:$binding})-[h:HEAD]->(:Revision) DELETE h",
                    params,
                )
            self.conn.execute(
                "MATCH (a:AgentBinding {name:$binding}) "
                "CREATE (a)-[:HAS_REVISION]->(r:Revision "
                "{seq:$seq, active:$active, envelope:$envelope, operation:$op, package_hash:$hash}), "
                "(a)-[:HEAD]->(r)",
                params | {"hash": envelope["package_hash"]},
            )
            self.conn.commit()
            return envelope
        except Exception:
            self.conn.rollback()
            raise

    def record(self, envelope, manifest):
        row = self.conn.execute(
            "MATCH (:AgentBinding {name:$binding})-[:HAS_REVISION]->"
            "(r:Revision {seq:$seq, active:true, package_hash:$hash}) "
            "CREATE (r)<-[:USED_CONTEXT]-(n:Execution {payload:$payload, case_id:$id}) "
            "RETURN n.case_id AS id",
            {"binding": envelope["binding"], "seq": envelope["revision"], "hash": envelope["package_hash"],
             "payload": dumps(manifest), "id": manifest["case_id"]},
        ).fetchone()
        if row is None:
            self.conn.rollback()
            raise ValueError("missing live historical revision")
        self.conn.commit()

    def totals(self):
        return {
            label: self.conn.execute(f"MATCH (n:{label}) RETURN count(n) AS n").fetchone()["n"]
            for label in ("AgentBinding", "Revision", "Execution")
        }
