"""Run the workbench's shared Shape fixtures offline against the reference engine."""

from copy import deepcopy
import json
from pathlib import Path

from pyshacl import validate
from rdflib import Graph, Namespace, RDF, RDFS
from rdflib.namespace import SH

ROOT = Path(__file__).resolve().parent
FR = Namespace("urn:filing-relay:review:")


def graph_for(cases):
    graph = Graph()
    for concept in {case["concept"] for case in cases}:
        graph.add((FR[concept], RDFS.subClassOf, FR.DerivedFinancialFact))
    for case in cases:
        node = FR[f"answer/{case['id']}"]
        graph.add((node, RDF.type, FR[case["concept"]]))
        graph.add((node, FR.requestedScope, FR[case["requested"]]))
        for operand in case["inputs"]:
            fact = FR[f"fact/{case['id']}/{operand['fact']}"]
            graph.add((node, FR.hasInput, fact))
            if operand.get("scope"):
                graph.add((fact, FR.reportingScope, FR[operand["scope"]]))
    return graph


def main():
    cases = json.loads((ROOT / "shape-fixtures.json").read_text())
    shapes = Graph().parse(ROOT / "comparable-fact.ttl", format="turtle")
    _, report, _ = validate(graph_for(cases), shacl_graph=shapes, inference="none")
    failed = {str(node).rsplit("/", 1)[-1] for node in report.objects(None, SH.focusNode)}
    assert failed == {case["id"] for case in cases if not case["conforms"]}, failed
    components = {component for component in report.objects(None, SH.sourceConstraintComponent)}
    assert SH.MaxCountConstraintComponent in components and SH.EqualsConstraintComponent in components
    print(f"{len(cases)} cases · {len(failed)} failed · both subclass targets evaluated")

    baseline = next(case for case in cases if case["id"] == "jci-current")
    for case, label in ((deepcopy(baseline), "missing input scope"), (deepcopy(baseline), "uniform wrong scope")):
        if label == "missing input scope":
            del case["inputs"][0]["scope"]
        else:
            for value in case["inputs"]:
                value["scope"] = "jci-reported"
        conforms, _, _ = validate(graph_for([case]), shacl_graph=shapes, inference="none")
        assert not conforms, label
        print(f"Rejected: {label}")


if __name__ == "__main__":
    main()
