package gluless

import (
	"fmt"
	"strings"
)

// Offline proof checking, the Go port of gluless.verify: re-derive a run's
// verdict from its record (a RunStore snapshot or a Result) and the contract it
// names. Every digest is recomputed in the IR canonical form; authority is
// re-decided by Evaluate; goals and evidence assertions are re-judged on the
// recorded observation. Nothing here does I/O. Check names, order and verdicts
// match the reference runtime, so a record proven in one runtime verifies the
// same way in the other (conformance/v0.1/verify).

// VerifyCheck is one re-derived judgement.
type VerifyCheck struct {
	Name   string
	Passed bool
	Detail string
}

// Report is the ordered list of checks; Verified only when all pass.
type Report struct{ Checks []VerifyCheck }

// Verified reports whether every check passed.
func (r Report) Verified() bool {
	if len(r.Checks) == 0 {
		return false
	}
	for _, c := range r.Checks {
		if !c.Passed {
			return false
		}
	}
	return true
}

// Failed lists the names of failing checks, in order.
func (r Report) Failed() []string {
	out := []string{}
	for _, c := range r.Checks {
		if !c.Passed {
			out = append(out, c.Name)
		}
	}
	return out
}

// Lines renders NAME=PASS|FAIL detail, then VERIFIED=YES|NO.
func (r Report) Lines() []string {
	out := []string{}
	for _, c := range r.Checks {
		v := "FAIL"
		if c.Passed {
			v = "PASS"
		}
		line := c.Name + "=" + v
		if c.Detail != "" {
			line += " " + c.Detail
		}
		out = append(out, line)
	}
	if r.Verified() {
		return append(out, "VERIFIED=YES")
	}
	return append(out, "VERIFIED=NO")
}

var invocationKinds = map[string]string{"state_observation": "observation", "mutation_action": "mutation"}

func mapOf(v any) map[string]any {
	m, _ := v.(map[string]any)
	return m
}

func provStrings(v any) (map[string]string, bool) {
	m, ok := v.(map[string]any)
	if !ok {
		return nil, false
	}
	out := map[string]string{}
	for k, e := range m {
		s, ok := e.(string)
		if !ok {
			return nil, false
		}
		out[k] = s
	}
	return out, true
}

func without(m map[string]any, key string) map[string]any {
	out := map[string]any{}
	for k, v := range m {
		if k != key {
			out[k] = v
		}
	}
	return out
}

// Verify re-derives the verdict of one run record against contract c.
func Verify(c *Contract, record map[string]any) Report { return VerifyHead(c, record, "") }

// VerifyHead is Verify with the ledger head published when the run ended
// pinned: a record re-sealed after any rewrite no longer matches it.
func VerifyHead(c *Contract, record map[string]any, head string) Report {
	var rep Report
	add := func(name string, ok bool, detail string) {
		rep.Checks = append(rep.Checks, VerifyCheck{Name: name, Passed: ok, Detail: detail})
	}

	run := strOf(record["run_id"])
	if run == "" {
		run = strOf(record["run"])
	}
	evList, isList := record["evidence"].([]any)
	if run == "" || !isList {
		add("RECORD", false, "not a run record: needs run_id (or run), contract_ref and an evidence list")
		return rep
	}
	evidence := make([]map[string]any, len(evList))
	for i, e := range evList {
		evidence[i] = mapOf(e)
	}
	add("RECORD", true, fmt.Sprintf("run=%s status=%v evidence=%d", run, record["status"], len(evidence)))

	ref := c.Ref()
	if got := strOf(record["contract_ref"]); got == ref {
		add("CONTRACT_DIGEST", true, "contract="+ref)
	} else {
		add("CONTRACT_DIGEST", false, fmt.Sprintf("record names %s, contract is %s", got, ref))
	}

	vs := Validate(c)
	msgs := make([]string, len(vs))
	for i, v := range vs {
		msgs[i] = v.Code + ": " + v.Message
	}
	add("CONTRACT_VALID", len(vs) == 0, strings.Join(msgs, "; "))

	// EVIDENCE: integrity and binding of every item.
	bad := []string{}
	byDigest := map[string]int{}
	for i, ev := range evidence {
		claim, cok := ev["claim"].(map[string]any)
		source, sok := ev["source"].(map[string]any)
		prov, pok := provStrings(ev["provenance"])
		kind, kok := ev["kind"].(string)
		if ev == nil || !cok || !sok || !pok || !kok {
			bad = append(bad, fmt.Sprintf("#%d malformed", i))
			continue
		}
		digest := evidenceDigest(kind, claim, source, prov)
		if strOf(ev["digest"]) != digest {
			bad = append(bad, fmt.Sprintf("#%d digest %s != %s", i, strOf(ev["digest"]), digest))
		} else if strOf(ev["id"]) != evidenceID(digest) {
			bad = append(bad, fmt.Sprintf("#%d id %s does not match its digest", i, strOf(ev["id"])))
		}
		if prov["run"] != run || prov["contract"] != c.ID || prov["contract_ref"] != ref {
			bad = append(bad, fmt.Sprintf("#%d provenance %v is not run=%s contract=%s", i, prov, run, ref))
		}
		byDigest[digest] = i
	}
	if len(bad) > 0 {
		add("EVIDENCE", false, strings.Join(bad, "; "))
	} else {
		add("EVIDENCE", true, fmt.Sprintf("%d digests recompute", len(evidence)))
	}

	// LEDGER: one chain from genesis, ending where the record and the pin say.
	link := ledgerGenesis(ref, run)
	broken := []string{}
	for i, ev := range evidence {
		if strOf(mapOf(ev["provenance"])["prev"]) != link {
			to := "genesis"
			if i > 0 {
				to = fmt.Sprintf("#%d", i-1)
			}
			broken = append(broken, fmt.Sprintf("#%d prev does not link to %s", i, to))
		}
		link = strOf(ev["digest"])
	}
	if h, ok := record["ledger_head"]; ok && h != nil && strOf(h) != link {
		broken = append(broken, fmt.Sprintf("record ledger_head %v is not the chain head %s", h, link))
	}
	if head != "" && head != link {
		broken = append(broken, fmt.Sprintf("chain head %s is not the pinned head %s", link, head))
	}
	switch {
	case len(broken) > 0:
		add("LEDGER", false, strings.Join(broken, "; "))
	case head != "":
		add("LEDGER", true, "head="+link+" (pinned)")
	default:
		add("LEDGER", true, "head="+link)
	}

	// AUTHORITY: every invocation shown by the evidence was permitted.
	utilities := map[string]*Utility{}
	for i := range c.Utilities {
		utilities[c.Utilities[i].ID] = &c.Utilities[i]
	}
	verifyAuthority(c, record, evidence, utilities, ref, run, add)

	// BUDGET: re-counted from the evidence, not taken from the record's report.
	ceilings, _ := Budgets(c)
	invoked := []string{}
	for _, ev := range evidence {
		if _, ok := invocationKinds[strOf(ev["kind"])]; ok {
			invoked = append(invoked, strOf(mapOf(ev["source"])["utility"]))
		}
	}
	over := []string{}
	if n, ok := ceilings["calls"]; ok && int64(len(invoked)) > n {
		over = append(over, fmt.Sprintf("calls %d > %d", len(invoked), n))
	}
	if n, ok := ceilings["spend"]; ok {
		var spend int64
		for _, id := range invoked {
			if u := utilities[id]; u != nil && u.Cost != nil {
				spend += *u.Cost
			}
		}
		if spend > n {
			over = append(over, fmt.Sprintf("spend %d > %d", spend, n))
		}
	}
	if n, ok := ceilings["wall_time_ms"]; ok {
		used, have := budgetUsed(record, "wall_time_ms")
		if !have || used > float64(n) {
			over = append(over, fmt.Sprintf("wall_time_ms %v > %d", used, n))
		}
	}
	if len(over) > 0 {
		add("BUDGET", false, strings.Join(over, "; "))
	} else if len(ceilings) == 0 {
		add("BUDGET", true, "ceilings=none")
	} else {
		add("BUDGET", true, fmt.Sprintf("ceilings=%v", ceilings))
	}

	// PLAN: planning decisions are declared nondeterminism; each is digest-bound.
	plans, _ := record["plan"].([]any)
	planBad := []string{}
	for i, p := range plans {
		pm := mapOf(p)
		body := without(pm, "digest")
		body["contract"], body["run"] = ref, run
		if Digest(body) != strOf(pm["digest"]) {
			planBad = append(planBad, fmt.Sprintf("#%d step %v", i, pm["step"]))
		}
	}
	if len(planBad) > 0 {
		add("PLAN", false, "digest does not recompute: "+strings.Join(planBad, ", "))
	} else {
		add("PLAN", true, fmt.Sprintf("%d decisions", len(plans)))
	}

	// COMPLETION: the last word is an evidence_check over a fresh observation.
	var observation, final map[string]any
	if len(evidence) == 0 || strOf(evidence[len(evidence)-1]["kind"]) != "evidence_check" {
		add("COMPLETION", false, "record does not end with an evidence_check")
	} else {
		final = evidence[len(evidence)-1]
		claim := mapOf(final["claim"])
		idx, ok := byDigest[strOf(claim["observation"])]
		switch {
		case !ok || strOf(evidence[idx]["kind"]) != "state_observation":
			add("COMPLETION", false, fmt.Sprintf("evidence_check names observation %v, not in the record", claim["observation"]))
		case mutatedAfter(evidence[idx+1:]):
			add("COMPLETION", false, "goals were judged on state observed before the last mutation")
		case strOf(mapOf(claim["response"])["evidence"]) != strOf(claim["observation"]):
			add("COMPLETION", false, "response facts are not those of the named observation")
		default:
			observation = evidence[idx]
			add("COMPLETION", true, fmt.Sprintf("observation=%s after the last mutation", strOf(observation["id"])))
		}
	}

	if observation == nil {
		add("GOALS", false, "no admissible observation to judge")
		add("EVIDENCE_POLICY", false, "no admissible observation to judge")
	} else {
		state := mapOf(observation["claim"])
		unmet := []string{}
		for _, g := range c.Goals {
			if ok, err := EvaluateGoal(g.Expression, state); err != nil || !ok {
				unmet = append(unmet, g.ID)
			}
		}
		if len(unmet) > 0 {
			add("GOALS", false, "unmet: "+strings.Join(unmet, ", "))
		} else {
			add("GOALS", true, fmt.Sprintf("%d goals hold", len(c.Goals)))
		}

		ctx := map[string]any{}
		for k, v := range state {
			ctx[k] = v
		}
		fclaim := mapOf(final["claim"])
		response := mapOf(fclaim["response"])
		if response == nil {
			response = map[string]any{}
		}
		ctx["response"] = response
		var required map[string]bool
		if c.EvidenceRequired != nil {
			required = map[string]bool{}
			for _, id := range c.EvidenceRequired {
				required[id] = true
			}
		}
		expected := []any{}
		failing := []string{}
		for _, req := range c.EvidenceRequirements {
			if required != nil && !required[req.ID] {
				continue
			}
			passed, err := EvaluateGoal(req.Assertion, ctx)
			passed = passed && err == nil
			expected = append(expected, map[string]any{"id": req.ID, "assertion": req.Assertion, "passed": passed})
			if !passed {
				failing = append(failing, req.ID)
			}
		}
		recorded, _ := fclaim["requirements"].([]any)
		switch {
		case recorded == nil || canonical(recorded, true) != canonical(expected, true):
			add("EVIDENCE_POLICY", false, "recorded requirement results differ from re-evaluation")
		case len(failing) > 0:
			add("EVIDENCE_POLICY", false, "unmet: "+strings.Join(failing, ", "))
		default:
			add("EVIDENCE_POLICY", true, fmt.Sprintf("%d requirements hold", len(expected)))
		}
	}

	add("STATUS", strOf(record["status"]) == "satisfied", fmt.Sprintf("status=%v", record["status"]))
	return rep
}

func mutatedAfter(evidence []map[string]any) bool {
	for _, e := range evidence {
		if strOf(e["kind"]) == "mutation_action" {
			return true
		}
	}
	return false
}

func budgetUsed(record map[string]any, dim string) (float64, bool) {
	budget := mapOf(record["budget"])
	if d := mapOf(budget[dim]); d != nil {
		return toNumber(d["used"])
	}
	key := dim
	if dim == "wall_time_ms" {
		key = "elapsed_ms"
	}
	return toNumber(budget[key])
}

func verifyAuthority(c *Contract, record map[string]any, evidence []map[string]any, utilities map[string]*Utility,
	ref, run string, add func(string, bool, string)) {
	approvals := []map[string]any{}
	list, _ := record["approvals"].([]any)
	for _, a := range list {
		am := mapOf(a)
		body := without(am, "digest")
		d := strOf(body["decision"])
		if strOf(body["contract"]) == "" || strOf(body["action"]) == "" || strOf(body["utility"]) == "" ||
			strOf(body["approver"]) == "" || (d != "approved" && d != "denied") {
			add("AUTHORITY", false, fmt.Sprintf("approval %v is not an Approval", am["digest"]))
			return
		}
		if Digest(body) != strOf(am["digest"]) {
			add("AUTHORITY", false, fmt.Sprintf("approval digest %v does not recompute", am["digest"]))
			return
		}
		if strOf(body["contract"]) == ref && d == "approved" {
			approvals = append(approvals, am)
		}
	}
	unused := append([]map[string]any{}, approvals...)
	take := func(match func(map[string]any) bool) bool {
		for i, a := range unused {
			if match(a) {
				unused = append(unused[:i], unused[i+1:]...)
				return true
			}
		}
		return false
	}
	problems := []string{}
	invocations := 0
	for i, ev := range evidence {
		kind, ok := invocationKinds[strOf(ev["kind"])]
		if !ok {
			continue
		}
		invocations++
		uid := strOf(mapOf(ev["source"])["utility"])
		u := utilities[uid]
		if u == nil {
			problems = append(problems, fmt.Sprintf("#%d %s is not a utility of this contract", i, uid))
			continue
		}
		if (kind == "mutation") != (u.Type == "mutation") {
			problems = append(problems, fmt.Sprintf("#%d %s (%s) recorded as %s", i, uid, u.Type, kind))
			continue
		}
		effect := Evaluate(c, u).Effect
		if effect == EffectAllow {
			continue
		}
		if effect != EffectApproval {
			problems = append(problems, fmt.Sprintf("#%d %s is %s under the Limits", i, uid, effect))
			continue
		}
		var found bool
		if kind == "mutation" {
			claim := mapOf(ev["claim"])
			inputs, has := claim["inputs"]
			if !has {
				inputs = map[string]any{}
			}
			action := Digest(map[string]any{"contract": ref, "run": run, "step": claim["step"], "kind": "mutation",
				"utility": uid, "inputs": inputs})
			if strOf(claim["action"]) != action {
				problems = append(problems, fmt.Sprintf("#%d %s action digest does not recompute", i, uid))
				continue
			}
			found = take(func(a map[string]any) bool { return strOf(a["action"]) == action && strOf(a["utility"]) == uid })
		} else {
			found = take(func(a map[string]any) bool { return strOf(a["utility"]) == uid })
		}
		if !found {
			problems = append(problems, fmt.Sprintf("#%d %s requires approval and no unused approved Approval binds to it", i, uid))
		}
	}
	if len(problems) > 0 {
		add("AUTHORITY", false, strings.Join(problems, "; "))
		return
	}
	add("AUTHORITY", true, fmt.Sprintf("%d invocations permitted, %d by approval", invocations, len(approvals)-len(unused)))
}
