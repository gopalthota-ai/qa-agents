"""Quality package rendering: 25 numbered sections (00-24) in Markdown plus the JSON model."""
from __future__ import annotations

import json
from pathlib import Path

from qa_core.schemas import Classification
from qa_core.schemas.planning import QualityPackage

SECTIONS = ["00 Summary", "01 Change", "02 Impact", "03 Risk", "04 Customer cohorts", "05 Applicability matrix", "06 Strategy", "07 Functional test design",
            "08 Coverage matrix", "09 Regression decisions", "10 Automation plan", "11 Performance plan", "12 Chaos & resilience plan", "13 Security & privacy plan",
            "14 Data plan", "15 UX & compatibility plan", "16 AI quality plan", "17 Patch & release plan", "18 Production verification", "19 Gate preview",
            "20 Auditor report", "21 Blind spots & assumptions", "22 Budget", "23 Cohort configuration matrix", "24 Appendix: traces"]

DOMAIN_SECTION = {"performance": 11, "chaos_resilience": 12, "security_privacy": 13, "data": 14, "ux_compatibility": 15, "ai_agentic": 16,
                  "release_upgrade_patch": 17, "production_operations": 18}


def _h(i: int) -> str:
    return f"## {SECTIONS[i]}"


def render_package(p: QualityPackage, pr_mode: bool = False) -> str:
    cs, r, m = p.changeset, p.risk, p.applicability
    out: list[str] = []
    cls_counts = {c.value: sum(1 for d in m.decisions if d.classification == c) for c in Classification}
    out += [f"# Quality package — {cs.title or cs.id}", "",
            f"`{p.workflow}` workflow · profile `{p.profile}` · product `{p.product_id}` · run `{p.run_id}` · {p.generated_at[:19]}Z", "",
            _h(0), "", f"**Risk {r.level}** (score {r.score}). {p.strategy.summary}", "",
            (f"- Applicability: {cls_counts['MANDATORY']} mandatory, {cls_counts['RECOMMENDED']} recommended, {cls_counts['CONDITIONAL']} conditional, "
             f"{cls_counts['NOT_APPLICABLE']} not applicable, {cls_counts['UNKNOWN']} unknown"),
            (f"- Test design: {len(p.test_cases)} cases ({sum(1 for c in p.test_cases if c.generated_by != 'template')} model-authored); "
             f"regression: run {len(p.regression.selected)} of {p.regression.total_tests} existing tests, {sum(1 for d in p.regression.decisions if d.decision.value == 'ADD')} tests to add"),
            f"- Gates: {', '.join(f'{g.gate_id}={g.state.value}' for g in p.gate_preview)}",
            (f"- Auditor: {p.audit.verdict} (grounding {p.audit.grounding_rate}); blind spots: {len(p.blind_spots)}; confidence: resolution {p.confidence.get('dependency_resolution')}, "
             f"test mapping {p.confidence.get('test_mapping')}"), ""]
    out += [_h(1), "", f"Source `{cs.source}` {cs.base_sha[:12] if cs.base_sha else ''} → {cs.head_sha[:12] if cs.head_sha else ''}; kinds: {', '.join(cs.change_kinds)}", "",
            "| file | status | +/- | tier |", "|---|---|---|---|", *[f"| `{f.path}` | {f.status} | +{f.additions}/-{f.deletions} | {f.tier or '-'} |" for f in cs.files[:40]], "",
            "Changed symbols: " + ", ".join(f"`{s.node_id}` ({s.kind})" for s in cs.symbols[:40]), ""]
    if cs.contract_changes:
        out += ["Contract changes:", *[f"- `{c.endpoint_id}`: {c.kind} {c.detail} (consumers: {', '.join(c.consumers) or 'none known'})" for c in cs.contract_changes], ""]
    if cs.dependency_changes:
        out += ["Dependency changes:", *[f"- {d.name}: {d.kind} {d.old or ''} → {d.new or ''}{' **major**' if d.major else ''}" for d in cs.dependency_changes], ""]
    im = p.impact_summary
    out += [_h(2), "", (f"{im.get('symbols', 0)} symbols, {len(im.get('endpoints', []))} endpoints, {len(im.get('tables', []))} tables, {len(im.get('tests', []))} tests"
                        f"{' (truncated)' if im.get('truncated') else ''}."), "",
            "- Endpoints: " + ", ".join(f"`{e}`" for e in im.get("endpoints", [])), "- Tables: " + ", ".join(f"`{t}`" for t in im.get("tables", [])),
            "- Boundaries: " + ", ".join(im.get("boundaries", [])) + "; flags: " + ", ".join(im.get("flags", [])),
            "- Existing tests reaching the change: " + ", ".join(f"`{t}`" for t in im.get("tests", [])[:30]), ""]
    if im.get("ranked_by_ai"):
        out += ["Model-ranked hot spots: " + ", ".join(f"`{n}`" for n in im["ranked_by_ai"][:10]), ""]
    out += [_h(3), "", f"**{r.level}** score {r.score}. Blast radius: {r.blast_radius}", "", "| factor | weight | value | evidence |", "|---|---|---|---|",
            *[f"| {f.name} | {f.weight} | {f.value} | {', '.join(f.evidence[:3])} |" for f in r.factors], "", *[f"- {x}" for x in r.reasons], ""]
    co = p.cohorts
    out += [_h(4), "", f"{len(co.affected)} of {co.cohorts_total} cohorts affected. Rollout order (least risk first): {', '.join(co.rollout_order)}", "",
            "| cohort | risk | why |", "|---|---|---|", *[f"| {a.cohort_id} | {a.risk} | {'; '.join(a.why)} |" for a in co.affected], ""]
    if co.assumptions:
        out += [*[f"- assumption: {a}" for a in co.assumptions], ""]
    out += [_h(5), "", "| capability | decision | source | justification | evidence / what would resolve |", "|---|---|---|---|---|"]
    order = {Classification.MANDATORY: 0, Classification.RECOMMENDED: 1, Classification.CONDITIONAL: 2, Classification.UNKNOWN: 3, Classification.NOT_APPLICABLE: 4}
    for d in sorted(m.decisions, key=lambda d: (order[d.classification], d.capability_id)):
        if pr_mode and d.classification == Classification.NOT_APPLICABLE:
            continue
        ev = ", ".join(f"`{n}`" for n in d.evidence.node_ids[:3]) or d.evidence.notes[:80]
        if d.classification == Classification.UNKNOWN:
            ev = "; ".join(d.what_would_resolve)[:140] or ev
        flag = " ⚠ review" if d.escalate_for_review else ""
        out.append(f"| {d.capability_id} | **{d.classification.value}**{flag} | {d.source.value} | {d.risk_justification[:110]} | {ev} |")
    if pr_mode:
        out.append(f"| … | NOT_APPLICABLE | rule | {cls_counts['NOT_APPLICABLE']} capabilities verified not applicable | see full package |")
    out.append("")
    s = p.strategy
    if p.prd_strategy is not None:
        out += [_h(6), "", *render_prd_strategy(p, heading=False).splitlines(), ""]
    else:
        out += [_h(6), "", s.summary, "", "Objectives:", *[f"- {o}" for o in s.objectives], "", "Exit criteria:", *[f"- {e}" for e in s.exit_criteria], "",
                "Environments: " + "; ".join(s.environments), "", "Risks:", *[f"- {x}" for x in s.risks], ""]
    out += [_h(7), "", f"{len(p.test_cases)} cases.", "", "| id | title | capability | type | prio | trace | by |", "|---|---|---|---|---|---|---|",
            *[f"| {c.id} | {c.title} | {c.capability_id} | {c.type} | {c.priority} | {', '.join(f'`{n}`' for n in c.trace.node_ids[:2])} | {c.generated_by} |" for c in p.test_cases], ""]
    if not pr_mode:
        for c in p.test_cases:
            out += [f"### {c.id} {c.title}", "", *([f"Preconditions: {'; '.join(c.preconditions)}"] if c.preconditions else []), "Steps:",
                    *[f"{i}. {st}" for i, st in enumerate(c.steps, 1)], "", "Expected:", *[f"- {e}" for e in c.expected], ""]
    cov = p.coverage_matrix
    out += [_h(8), "", "By capability: " + ", ".join(f"{k} ({len(v)})" for k, v in sorted(cov.get("by_capability", {}).items())), "",
            "| endpoint | cases |", "|---|---|", *[f"| `{k}` | {', '.join(v) or '**none**'} |" for k, v in cov.get("by_endpoint", {}).items()], ""]
    if cov.get("by_requirement"):
        out += ["| requirement | cases |", "|---|---|", *[f"| {k} | {', '.join(v) or '**none**'} |" for k, v in cov["by_requirement"].items()], ""]
    rg = p.regression
    changed_tests = sum(1 for d in rg.decisions if "test added or modified by the change" in d.reasons)
    out += [_h(9), "", (f"Select {len(rg.selected)} of {rg.total_tests}: changed in this change {changed_tests}, baseline {len(rg.baseline)}, "
                        f"impacted {len(rg.impacted)}, history {len(rg.history)}, "
                        f"expanded {len(rg.expanded)}, sampled {len(rg.sampled)} ({int(rg.sample_rate * 100)}% of {rg.excluded_count + len(rg.sampled)} excluded)."), "",
            "| test | decision | reasons |", "|---|---|---|",
            *[f"| `{d.test_id}` | {d.decision.value}{' (approval)' if d.requires_approval else ''} | {'; '.join(d.reasons)[:140]} |"
              for d in sorted(rg.decisions, key=lambda d: d.decision.value) if d.decision.value != "KEEP" or not pr_mode], ""]
    out += [_h(10), "", "Automation bundles are produced in Phase 3 (pytest/Playwright/Vitest plugins). Candidates: " +
            ", ".join(c.id for c in p.test_cases if c.automation_candidate) + ".", ""]
    plans = {pl.domain: pl for pl in p.domain_plans}
    for dom, idx in DOMAIN_SECTION.items():
        pl = plans.get(dom)
        out += [_h(idx), ""]
        if not pl:
            out += ["No applicable capability in this domain for this change (see 05 for the evidence).", ""]
            continue
        out += [pl.summary, "", f"Capabilities: {', '.join(pl.capability_ids)} · maturity: {pl.maturity} · by {pl.generated_by}", ""]
        for it in pl.items:
            extra = []
            if it.tool:
                extra.append(f"tool {it.tool}")
            if it.safety_class != "benign":
                extra.append(f"safety {it.safety_class}")
            if it.hypothesis:
                extra.append(f"hypothesis: {it.hypothesis}")
            if it.abort_conditions:
                extra.append("abort: " + "; ".join(it.abort_conditions))
            if it.workload:
                extra.append(f"workload {it.workload}")
            out.append(f"- **{it.id}** {it.title} — {it.detail} ({', '.join(f'`{t}`' for t in it.targets[:3])}){' · ' + ' · '.join(extra) if extra else ''}")
        out.append("")
    out += [_h(19), "", "| gate | state | reasons |", "|---|---|---|", *[f"| {g.gate_id} | **{g.state.value}** | {'; '.join(g.reasons)[:120]} |" for g in p.gate_preview], ""]
    a = p.audit
    out += [_h(20), "", f"Verdict **{a.verdict}** ({a.reason}); grounding {a.grounding_rate}; injection suspected: {a.injection_suspected}; model review: {a.llm_reviewed}", "",
            *[f"- [{f.severity}] {f.artifact}: {f.message}" for f in a.findings], ""]
    out += [_h(21), "", *[f"- **{b['kind']}**: {b['detail']}" for b in p.blind_spots], "", *[f"- assumption: {x}" for x in p.assumptions], ""]
    b = p.budget
    out += [_h(22), "", (f"profile {b.profile}: {b.calls} model calls ({b.cached_calls} cached), {b.tokens_used}/{b.token_budget} tokens, {b.wallclock_s}s/{b.wallclock_budget_s}s"
                         f"{' **exceeded**' if b.exceeded else ''}"), "", *[f"- skipped: {x}" for x in b.skipped], ""]
    out += [_h(23), "", f"Dimensions: {', '.join(co.dimensions_used) or 'none vary'}", ""]
    if co.matrix:
        keys = sorted({k for row in co.matrix for k in row})
        out += ["| " + " | ".join(keys) + " |", "|" + "---|" * len(keys), *["| " + " | ".join(str(row.get(k, "")) for k in keys) + " |" for row in co.matrix], ""]
    out += [_h(24), "", "Strategy trace: " + ", ".join(f"`{n}`" for n in s.trace.node_ids[:30]), "",
            "Seeds: " + ", ".join(f"`{x}`" for x in cs.seeds[:40]), ""]
    return "\n".join(out)


def render_prd_strategy(p: QualityPackage, heading: bool = True) -> str:
    """The PRD test strategy as a document a team can share: plain words, every line tied to a requirement."""
    st = p.prd_strategy
    if st is None:
        return ""
    kinds = [a.kind for a in st.approach]
    md: list[str] = []
    if heading:
        md += [f"# Test strategy: {p.changeset.title or p.run_id}", "", f"Product `{p.product_id}` · run `{p.run_id}` · {p.generated_at[:10]}", ""]
    cr = p.completeness
    md_gap: list[str] = []
    if cr is not None and cr.items:
        names = {"CONTRADICTION": "Contradictions", "OBLIGATION": "Possible obligations (confirm with legal or compliance)", "DERIVED": "Derived requirements (added to the test design)",
                 "QUESTION": "Open questions", "RECOMMENDED": "Recommendations (product owner decides)", "ASSUMPTION": "Assumptions"}
        md_gap += ["### 0. What the PRD doesn't say", "", cr.summary, ""]
        for k, label in names.items():
            its = [i for i in cr.items if i.kind == k]
            if its:
                md_gap += [f"**{label}**", "", *[f"- ({i.severity}) {i.text} — {', '.join(i.requirement_ids)}" + (f" [{'; '.join(i.references)}]" if i.references else "") for i in its], ""]
    md += md_gap
    bm = p.business_model
    if bm is not None and (bm.states or bm.decision_tables or bm.invariants):
        md += ["### 0b. Business model", ""]
        for sm in bm.states:
            md += [f"**{sm.entity}**: {' · '.join(sm.states)}" + (f" (final: {', '.join(sm.terminal)})" if sm.terminal else ""), "",
                   "| from | to | when | requirement |", "|---|---|---|---|", *[f"| {t.source} | {t.target} | {t.trigger} | {t.requirement_id} |" for t in sm.transitions], ""]
        for tb in bm.decision_tables:
            md += [f"**Rule: {tb.rule}, by {tb.dimension}**", "", f"| {tb.dimension} | outcome | requirement |", "|---|---|---|",
                   *[f"| {r.condition} | {r.outcome if r.defined else '**not specified**'} | {r.requirement_id or '-'} |" for r in tb.rows], ""]
        if bm.invariants:
            md += ["**Invariants**", "", *[f"- ({iv.kind}) {iv.text} — {iv.requirement_id}" for iv in bm.invariants], ""]
    md += ["### 1. Summary", "", f"**Risk: {st.risk_level}.** {st.summary}", "",
           "### 2. Objectives", "", *[f"- {o}" for o in st.objectives], "",
           "### 3. Scope", "", *[f"- In: {x}" for x in st.scope_in], *[f"- Out: {x}" for x in st.scope_out], ""]
    if st.open_questions:
        md += ["Open questions:", *[f"- {q}" for q in st.open_questions], ""]
    md += ["### 4. Approach: kinds of testing", "", "| priority | kind of testing | what it proves | how | for |", "|---|---|---|---|---|",
           *[f"| {a.priority} | **{a.kind}** | {a.proves} | {a.how} | {', '.join(a.requirement_ids)} |" for a in st.approach], "",
           "#### Why each kind of testing is needed", ""]
    for a in st.approach:
        md += [f"**{a.kind}** ({a.priority}): proves that {a.proves}.", "",
               *[f"- {r.requirement_id}" + (f": “{r.quote}”" if r.quote else "") + (f" ({r.signal})" if r.signal else "") for r in a.reasons],
               *([f"- What could go wrong without it: {a.risk}."] if a.risk else []), *([f"- If that reached users: {a.impact}."] if a.impact else []),
               *([f"- {a.priority_why}."] if a.priority_why else []), ""]
    if st.not_included:
        md += ["#### Not included, and why", "", "| kind of testing | why it's left out | add it when |", "|---|---|---|",
               *[f"| {x.kind} | {x.reason} | {x.revisit_when} |" for x in st.not_included], ""]
    md += [
           "### 5. Top risks", "", "| risk | requirements | how the strategy covers it |", "|---|---|---|",
           *[f"| {r.risk} | {', '.join(r.requirement_ids)} | {r.mitigation} |" for r in st.risks], "",
           "### 6. Requirements and kinds of testing", "", "| requirement | " + " | ".join(kinds) + " | test cases |", "|---|" + "---|" * (len(kinds) + 1),
           *[f"| {r.id} | " + " | ".join("●" if k in st.matrix.get(r.id, []) else "" for k in kinds) + f" | {st.case_counts.get(r.id, 0)} |" for r in p.requirements], "",
           "### 7. Test data and environments", "", *[f"- Data: {d}" for d in st.test_data], *[f"- Environment: {e}" for e in st.environments], "",
           "### 8. Entry and exit criteria", "", "Entry:", *[f"- {e}" for e in st.entry_criteria], "", "Exit:", *[f"- {e}" for e in st.exit_criteria], "",
           "### 9. Automation", "", f"- Automated: {', '.join(st.automated)}", *[f"- Manual: {m}" for m in st.manual], ""]
    if st.specialists:
        md += ["### 10. Specialist architects", "",
               "| specialist | verdict | why |", "|---|---|---|",
               *[f"| {sp.role} | {sp.verdict.replace('_', ' ').lower()} | {sp.verdict_why} |" for sp in st.specialists], ""]
        for sp in st.specialists:
            if sp.verdict == "NOT_NEEDED":
                continue
            md += [f"#### {sp.role}", "", f"**{sp.verdict.replace('_', ' ').capitalize()}:** {sp.verdict_why}. {sp.summary}", ""]
            if sp.findings:
                md += ["What the PRD says:", *[f"- {f}" for f in sp.findings], ""]
            if sp.model:
                md += [f"{sp.model_title}:", "", "| | detail | requirements | reference | covered by |", "|---|---|---|---|---|",
                       *[f"| **{m.title}** | {m.detail} | {', '.join(m.requirement_ids)} | {m.reference} | {m.test} |" for m in sp.model], ""]
            if sp.calculations:
                md += ["Capacity model:", "", "| | value | where it comes from |", "|---|---|---|",
                       *[f"| **{c.metric}** | {c.value} | {c.basis} |" for c in sp.calculations], ""]
            md += ["Tests:", "", "| priority | test | why | how | when |", "|---|---|---|---|---|",
                   *[f"| {t.priority} | **{t.name}** | {t.why} | {t.how} | {t.stage} |" for t in sp.tests], ""]
            for label, items in (("Questions for the product owner", sp.gaps), ("Environment and data", sp.environment), ("Tools", sp.tools),
                                 ("Entry criteria", sp.entry_criteria), ("Exit criteria", sp.exit_criteria), ("Metrics to report", sp.metrics),
                                 ("Assumptions", sp.assumptions)):
                if items:
                    md += [f"{label}:", *[f"- {x}" for x in items], ""]
    return "\n".join(md)


def write_package(p: QualityPackage, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md = out_dir / f"{p.run_id}.md"
    js = out_dir / f"{p.run_id}.json"
    md.write_text(render_package(p))
    if p.prd_strategy is not None:
        (out_dir / f"{p.run_id}-test-strategy.md").write_text(render_prd_strategy(p))
    js.write_text(json.dumps(json.loads(p.model_dump_json()), indent=1))
    return md, js
