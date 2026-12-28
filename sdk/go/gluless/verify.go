package gluless

import (
	"encoding/json"
	"fmt"
	"math"
	"math/big"
	"sort"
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

// finite reports a decoded JSON value whose numbers are all finite: a literal
// such as 1e400 is not, matching the reference runtime.
func finite(v any) bool {
	switch x := v.(type) {
	case json.Number:
		if _, err := x.Int64(); err == nil || !strings.ContainsAny(string(x), ".eE") {
			return true
		}
		f, err := x.Float64()
		return err == nil && !math.IsInf(f, 0) && !math.IsNaN(f)
	case float64:
		return !math.IsInf(x, 0) && !math.IsNaN(x)
	case []any:
		for _, e := range x {
			if !finite(e) {
				return false
			}
		}
	case map[string]any:
		for _, e := range x {
			if !finite(e) {
				return false
			}
		}
	}
	return true
}

// wellFormed is an evidence item with each field of its declared type.
func wellFormed(ev map[string]any) bool {
	if ev == nil {
		return false
	}
	_, k := ev["kind"].(string)
	claim, c := ev["claim"].(map[string]any)
	source, s := ev["source"].(map[string]any)
	_, p := provStrings(ev["provenance"])
	_, d := ev["digest"].(string)
	_, i := ev["id"].(string)
	return k && c && s && p && d && i && finite(claim) && finite(source)
}

var approvalKeys = []string{"contract", "action", "utility", "decision", "approver", "reason", "ir_version", "digest"}

// approvalOK is exactly the Approval IR keys plus its digest, each of its type.
func approvalOK(a map[string]any) bool {
	if a == nil || len(a) != len(approvalKeys) {
		return false
	}
	for _, k := range approvalKeys {
		if _, ok := a[k]; !ok {
			return false
		}
	}
	for _, k := range []string{"contract", "action", "utility", "approver", "digest"} {
		if _, ok := a[k].(string); !ok {
			return false
		}
	}
	if d := a["decision"]; d != "approved" && d != "denied" {
		return false
	}
	if r := a["reason"]; r != nil {
		if _, ok := r.(string); !ok {
			return false
		}
	}
	return a["ir_version"] == IRVersion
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

// DecodeRecord decodes a run record the way Verify expects it: numbers kept
// as json.Number, so digests re-derive byte-for-byte.
func DecodeRecord(data []byte) (map[string]any, error) { return loadState(data) }

// Verify re-derives the verdict of one run record (decoded with DecodeRecord)
// against contract c. Malformed input fails a check; it never panics.
func Verify(c *Contract, record map[string]any) Report { return VerifySigned(c, record, "", "") }

// VerifyHead is Verify with the ledger head published when the run ended
// pinned ("" is no pin): a record re-sealed after any rewrite of its evidence
// or approvals no longer matches it.
func VerifyHead(c *Contract, record map[string]any, head string) Report {
	return VerifySigned(c, record, head, "")
}

// VerifySigned is VerifyHead that also requires the record's attestation to be
// signed by `signer` (a did:key); "" requires nothing but still checks any
// attestation present.
func VerifySigned(c *Contract, record map[string]any, head string, signer string) (rep Report) {
	defer func() {
		if p := recover(); p != nil {
			rep.Checks = append(rep.Checks, VerifyCheck{Name: "RECORD", Passed: false,
				Detail: fmt.Sprintf("verifier could not read the record: %v", p)})
		}
	}()
	add := func(name string, ok bool, detail string) {
		rep.Checks = append(rep.Checks, VerifyCheck{Name: name, Passed: ok, Detail: detail})
	}

	if record == nil {
		add("RECORD", false, "not a run record: not a JSON object")
		return rep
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
	add("RECORD", true, fmt.Sprintf("run=%s status=%v evidence=%d", run, record["status"], len(evList)))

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
	// A malformed item is kept in place (so positions still count) as an
	// empty, kindless item.
	bad := []string{}
	byDigest := map[string]int{}
	evidence := make([]map[string]any, len(evList))
	for i, e := range evList {
		ev := mapOf(e)
		if !wellFormed(ev) {
			bad = append(bad, fmt.Sprintf("#%d malformed", i))
			evidence[i] = map[string]any{}
			continue
		}
		evidence[i] = ev
		prov, _ := provStrings(ev["provenance"])
		digest := evidenceDigest(strOf(ev["kind"]), mapOf(ev["claim"]), mapOf(ev["source"]), prov)
		if f, ok := prov["evidence_format"]; !ok || f != EvidenceFormat {
			bad = append(bad, fmt.Sprintf("#%d evidence_format %q is not %q", i, f, EvidenceFormat))
		} else if strOf(ev["digest"]) != digest {
			bad = append(bad, fmt.Sprintf("#%d digest %s != %s", i, strOf(ev["digest"]), digest))
		} else if strOf(ev["id"]) != evidenceID(digest) {
			bad = append(bad, fmt.Sprintf("#%d id %s does not match its digest", i, strOf(ev["id"])))
		}
		src := mapOf(ev["source"])
		_, utilStr := src["utility"].(string)
		srcOK := utilStr
		for k := range src {
			if k != "utility" && !invocationKeys[k] {
				srcOK = false
			}
		}
		if t, has := src["tokens"]; has {
			if n, isInt := toInt64(t); !isInt || n < 0 {
				srcOK = false
			} else if _, isBool := t.(bool); isBool {
				srcOK = false
			}
		}
		if !srcOK {
			keys := make([]string, 0, len(src))
			for k := range src {
				keys = append(keys, k)
			}
			sort.Strings(keys)
			bad = append(bad, fmt.Sprintf("#%d source keys %v are not utility + [action inputs step]", i, keys))
		}
		if prov["run"] != run || prov["contract"] != c.ID || prov["contract_ref"] != ref {
			bad = append(bad, fmt.Sprintf("#%d provenance is not run=%s contract=%s", i, run, ref))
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
	for i, e := range evList {
		ev := mapOf(e)
		if prev, ok := mapOf(ev["provenance"])["prev"].(string); !ok || prev != link {
			to := "genesis"
			if i > 0 {
				to = fmt.Sprintf("#%d", i-1)
			}
			broken = append(broken, fmt.Sprintf("#%d prev does not link to %s", i, to))
		}
		link = strOf(ev["digest"])
	}
	if h, ok := record["ledger_head"]; ok && h != nil {
		if hs, isStr := h.(string); !isStr || hs != link {
			broken = append(broken, fmt.Sprintf("record ledger_head %v is not the chain head %s", h, link))
		}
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
		// Unpinned, LEDGER proves only internal consistency: a forger who reseals
		// every item and the record's own ledger_head passes.
		add("LEDGER", true, "head="+link+" (unpinned: detects edits, drops and reorders, not a whole-record reseal; pass --head)")
	}

	// AUTHORITY: every invocation shown by the evidence was permitted.
	utilities := map[string]*Utility{}
	for i := range c.Utilities {
		utilities[c.Utilities[i].ID] = &c.Utilities[i]
	}
	verifyAuthority(c, record, evidence, utilities, ref, run, add)
	verifyUnproven(c, record, evidence, add)
	verifySignature(record, ref, run, signer, add)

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
		// Summed exactly (no int64 wrap or saturation), as the reference runtime does.
		spend := new(big.Int)
		for _, id := range invoked {
			if u := utilities[id]; u != nil && u.Cost != nil {
				spend.Add(spend, big.NewInt(*u.Cost))
			}
		}
		if spend.Cmp(big.NewInt(n)) > 0 {
			over = append(over, fmt.Sprintf("spend %s > %d", spend, n))
		}
	}
	if n, ok := ceilings["wall_time_ms"]; ok {
		used, have := budgetUsed(record, "wall_time_ms")
		if c, ordered := pyCompare(used, pyNum{isInt: true, i: big.NewInt(n)}); !have || !ordered || c > 0 {
			over = append(over, fmt.Sprintf("wall_time_ms %v > %d", used, n))
		}
	}
	if n, ok := ceilings["tokens"]; ok {
		// Every invocation but the last must have started under the ceiling.
		running := new(big.Int)
		for idx, ev := range evidence {
			if _, isInv := invocationKinds[strOf(ev["kind"])]; !isInv {
				continue
			}
			if running.Cmp(big.NewInt(n)) >= 0 {
				over = append(over, fmt.Sprintf("tokens invocation #%d started at %s >= %d", idx, running, n))
				break
			}
			if t, has := mapOf(ev["source"])["tokens"]; has {
				if v, isInt := toInt64(t); isInt {
					if _, isBool := t.(bool); !isBool {
						running.Add(running, big.NewInt(v))
					}
				}
			}
		}
	}
	if n, ok := ceilings["deadline"]; ok {
		used, have := budgetUsed(record, "deadline")
		if c, ordered := pyCompare(used, pyNum{isInt: true, i: big.NewInt(n)}); !have || !ordered || c > 0 || !used.isInt {
			over = append(over, fmt.Sprintf("deadline last invocation at %v > %d", used, n))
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
	planBad := []string{}
	var plans []any
	if p, has := record["plan"]; has && p != nil {
		var ok bool
		if plans, ok = p.([]any); !ok {
			planBad = append(planBad, "plan is not a list")
		}
	}
	for i, p := range plans {
		pm := mapOf(p)
		body := without(pm, "digest")
		body["contract"], body["run"] = ref, run
		if pm == nil || !finite(pm) || Digest(body) != strOf(pm["digest"]) {
			planBad = append(planBad, fmt.Sprintf("#%d", i))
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
		obs, isStr := claim["observation"].(string)
		idx, ok := byDigest[obs]
		ok = ok && isStr
		switch {
		case !ok || strOf(evidence[idx]["kind"]) != "state_observation":
			add("COMPLETION", false, fmt.Sprintf("evidence_check names observation %v, not in the record", claim["observation"]))
		case mutatedAfter(evidence[idx+1:]):
			add("COMPLETION", false, "goals were judged on state observed before the last mutation")
		case mapOf(claim["response"]) == nil || strOf(mapOf(claim["response"])["evidence"]) != strOf(claim["observation"]):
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
		ctx["response"] = fclaim["response"]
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
		// Compare canonical forms: 1 is not true in the record.
		switch {
		case canonical(map[string]any{"r": fclaim["requirements"]}, true) != canonical(map[string]any{"r": expected}, true):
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

func budgetUsed(record map[string]any, dim string) (pyNum, bool) {
	budget := mapOf(record["budget"])
	if d := mapOf(budget[dim]); d != nil {
		return toPyNum(d["used"])
	}
	key := dim
	switch dim {
	case "wall_time_ms":
		key = "elapsed_ms"
	case "deadline":
		key = "last_at_ms"
	}
	return toPyNum(budget[key])
}

func verifyAuthority(c *Contract, record map[string]any, evidence []map[string]any, utilities map[string]*Utility,
	ref, run string, add func(string, bool, string)) {
	problems := []string{}
	approvals := []map[string]any{}
	// Approvals come from the ledger; the record's list is only a copy of them.
	listed := []any{}
	for _, ev := range evidence {
		if strOf(ev["kind"]) == "approval" {
			listed = append(listed, ev["claim"])
		}
	}
	copied := record["approvals"]
	if copied == nil {
		copied = []any{}
	}
	if canonical(map[string]any{"a": copied}, true) != canonical(map[string]any{"a": listed}, true) {
		problems = append(problems, "record approvals differ from the approvals in the ledger")
	}
	for j, a := range listed {
		am := mapOf(a)
		switch {
		case !approvalOK(am):
			problems = append(problems, fmt.Sprintf("approval #%d is not an Approval", j))
		case Digest(without(am, "digest")) != strOf(am["digest"]):
			problems = append(problems, fmt.Sprintf("approval #%d digest does not recompute", j))
		case strOf(am["contract"]) == ref && am["decision"] == "approved":
			approvals = append(approvals, am)
		}
	}
	unused := append([]map[string]any{}, approvals...)
	invocations := 0
	for i, ev := range evidence {
		kind, ok := invocationKinds[strOf(ev["kind"])]
		if !ok {
			continue
		}
		invocations++
		source := mapOf(ev["source"])
		uid, _ := source["utility"].(string)
		u := utilities[uid]
		if u == nil {
			problems = append(problems, fmt.Sprintf("#%d %v is not a utility of this contract", i, source["utility"]))
			continue
		}
		if (kind == "mutation") != (u.Type == "mutation") {
			problems = append(problems, fmt.Sprintf("#%d %s (%s) recorded as %s", i, uid, u.Type, kind))
			continue
		}
		inputs, has := source["inputs"]
		if !has {
			inputs = map[string]any{}
		}
		action := Digest(map[string]any{"contract": ref, "run": run, "step": source["step"], "kind": kind,
			"utility": uid, "inputs": inputs})
		if a, isStr := source["action"].(string); !isStr || a != action {
			problems = append(problems, fmt.Sprintf("#%d %s action digest does not recompute from its step and inputs", i, uid))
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
		found := false
		for k, a := range unused {
			if strOf(a["action"]) == action && strOf(a["utility"]) == uid {
				unused = append(unused[:k], unused[k+1:]...)
				found = true
				break
			}
		}
		if !found {
			problems = append(problems, fmt.Sprintf("#%d %s requires approval and no unused approved Approval binds to its action", i, uid))
		}
	}
	if len(problems) > 0 {
		add("AUTHORITY", false, strings.Join(problems, "; "))
		return
	}
	add("AUTHORITY", true, fmt.Sprintf("%d invocations permitted, %d by approval", invocations, len(approvals)-len(unused)))
}

// UNPROVEN: markers are reported; an unproven goal can never have been satisfied
// autonomously and an unproven utility can never have been invoked.
func verifyUnproven(c *Contract, record map[string]any, evidence []map[string]any, add func(string, bool, string)) {
	var goals, utils, executed, problems, markers []string
	for _, g := range c.Goals {
		if IsUnprovenGoal(g.Expression) {
			goals = append(goals, g.ID)
			markers = append(markers, "goal "+g.ID)
		}
	}
	invoked := map[string]bool{}
	for _, ev := range evidence {
		if _, ok := invocationKinds[strOf(ev["kind"])]; ok {
			invoked[strOf(mapOf(ev["source"])["utility"])] = true
		}
	}
	for i := range c.Utilities {
		u := &c.Utilities[i]
		if Evaluate(c, u).Effect == EffectUnproven {
			utils = append(utils, u.ID)
			markers = append(markers, "utility "+u.ID)
			if invoked[u.ID] {
				executed = append(executed, u.ID)
			}
		}
	}
	if len(goals) > 0 && strOf(record["status"]) == "satisfied" {
		problems = append(problems, "goal(s) "+strings.Join(goals, ", ")+" are UNPROVEN but the record claims satisfied")
	}
	if len(executed) > 0 {
		problems = append(problems, "UNPROVEN utility(ies) "+strings.Join(executed, ", ")+" were invoked")
	}
	switch {
	case len(problems) > 0:
		add("UNPROVEN", false, strings.Join(problems, "; "))
	case len(markers) > 0:
		add("UNPROVEN", true, "markers: "+strings.Join(markers, ", "))
	default:
		add("UNPROVEN", true, "no UNPROVEN markers")
	}
}

// SIGNATURE: who produced the record. Absent attestation passes unless a signer is required.
func verifySignature(record map[string]any, ref, run, signer string, add func(string, bool, string)) {
	att, present := record["attestation"]
	if m, isMap := att.(map[string]any); !present || att == nil || (isMap && m == nil) {
		detail := errUnsigned.Error()
		if signer != "" {
			detail += "; signer " + signer + " required"
		}
		add("SIGNATURE", signer == "", detail)
		return
	}
	who, err := VerifyAttestation(att, ref, run, record["ledger_head"], record["status"])
	if err != nil {
		add("SIGNATURE", false, err.Error())
		return
	}
	if signer != "" && who != signer {
		add("SIGNATURE", false, "signed by "+who+", not the required "+signer)
		return
	}
	add("SIGNATURE", true, "signed by "+who)
}
