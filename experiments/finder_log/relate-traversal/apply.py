"""Install the isolated research extension in an extracted Relate 1.0.1 tree."""

from pathlib import Path
import sys


def main():
    root = Path(sys.argv[1])
    source = Path(__file__).with_name("agent_traversal.rs")
    executor = root / "relate/relate-executor/src/lib.rs"
    facade = root / "relate/relate/src/lib.rs"
    destination = executor.with_name(source.name)
    module = '\n#[cfg(feature = "research")]\npub mod agent_traversal;\n'
    marker = '// Agent-aware traversal research extension'
    api = f'\n{marker}\n' + '''
#[cfg(feature = "research")]
pub use relate_executor::agent_traversal;

#[cfg(feature = "research")]
impl Database {
    /// Execute a cohort of embedded agent reads under one publication guard.
    /// The host supplies the authenticated principal and protects governance writes.
    pub fn agent_traversal_batch(
        &self,
        principal: i64,
        requests: &[agent_traversal::Request],
        budget: usize,
        path: agent_traversal::Path,
    ) -> Result<agent_traversal::Batch> {
        let _read = self.inner.read_guard()?;
        self.inner.graph.agent_traversal_batch(principal, requests, budget, path)
    }
}
'''
    assert 'version = "1.0.1"' in (root / "Cargo.toml").read_text()
    assert "pub use graph::sol;" in executor.read_text()
    assert 'fn sol_graph' in facade.read_text()
    if module not in executor.read_text():
        executor.write_text(executor.read_text() + module)
    pristine = facade.read_text().split(marker, 1)[0].rstrip()
    facade.write_text(pristine + '\n' + api)
    destination.write_bytes(source.read_bytes())


if __name__ == "__main__":
    main()
