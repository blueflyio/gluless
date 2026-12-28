package gluless

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"time"
)

// The next-valid-action loop:
//
//	Observe -> Evaluate Goal -> Propose -> Authorize -> Execute -> Observe ...
//
// Deterministic ownership lives here (limits, budgets, evidence, results).
// Planning is trivial on purpose: the first read utility observes, the first
// permitted mutation utility is proposed. A planner replaces that later without
// changing the authority path.

// Options configure one run or resume.
type Options struct {
	ServerURL  string                    // base URL; else the utility's first declared server
	Inputs     map[string]map[string]any // utility id -> inputs
	Headers    map[string]string         // auth, sourced externally; never recorded
	Timeout    time.Duration             // per request; default DefaultTimeout
	HTTPClient *http.Client
	MaxSteps   int      // default 5
	Store      RunStore // required to resume after waiting_for_approval
}

// Result is the terminal record of a run.
type Result struct {
	Run             string               `json:"run"`
	Contract        string               `json:"contract"`
	Status          string               `json:"status"` // satisfied | blocked | waiting_for_approval | failed
	Goal            map[string]any       `json:"goal"`
	Invocations     []map[string]any     `json:"invocations"`
	LimitDecisions  []LimitDecision      `json:"limit_decisions"`
	Evidence        []Evidence           `json:"evidence"`
	Failure         *string              `json:"failure"`
	FinalState      map[string]any       `json:"final_state"`
	ContractRef     string               `json:"contract_ref"`
	PendingApproval map[string]any       `json:"pending_approval"`
	Approvals       []map[string]any     `json:"approvals"`
	Budget          map[string]BudgetUse `json:"budget"`
	// LedgerHead is the digest of the run's last evidence: the head of its
	// hash chain. Publish it and VerifyHead detects any rewrite of evidence or
	// approvals (plan records and wall time are outside the chain).
	LedgerHead string `json:"ledger_head"`
	// Attestation is present when the runtime had a signing identity:
	// {signer: did:key, payload, signature} over (contract, run, ledger_head, status).
	Attestation map[string]any `json:"attestation,omitempty"`
	// Plan is every planning decision: the menu offered, the choice, its digest. Never evidence.
	Plan []map[string]any `json:"plan"`
}

// ApprovalBindingError is an approval that does not bind to this run's exact
// contract and pending action. Nothing is invoked; the run stays waiting.
type ApprovalBindingError struct{ msg string }

func (e *ApprovalBindingError) Error() string { return e.msg }

type limitViolationError struct{ msg string }

func (e *limitViolationError) Error() string { return e.msg }

// Runtime executes one contract under one run id.
type Runtime struct {
	contract    *Contract
	runID       string
	ref         string
	Clock       func() time.Time
	world       map[string]any
	invocations []map[string]any
	decisions   []LimitDecision
	evidence    []Evidence
	approvals   []map[string]any
	budget      *budgetAccount
	// Signer is the runtime identity; when set, every snapshot and Result carry
	// an attestation over (contract, run, ledger_head, status).
	Signer *Signer
	plan   []map[string]any
	// Planner chooses the next mutation from the permitted menu; goal-directed by default.
	Planner Planner
}

// NewRuntime binds a runtime to a contract and run id.
func NewRuntime(c *Contract, runID string) *Runtime {
	signer, _ := SignerFromEnv() // an unreadable key file is no identity; Execute refuses nothing for it
	return &Runtime{contract: c, runID: runID, ref: c.Ref(), Clock: time.Now, Signer: signer, Planner: GoalDirectedPlanner{}}
}

func (r *Runtime) attest(status string) map[string]any {
	if r.Signer == nil {
		return nil
	}
	return r.Signer.Attest(r.ref, r.runID, r.ledgerHead(), status)
}

// attestValue is the snapshot field: JSON null when unsigned, as the reference runtime writes it.
func (r *Runtime) attestValue(status string) any {
	if a := r.attest(status); a != nil {
		return a
	}
	return nil
}

// ContractRef is '<id>@sha256:<hex>' of the contract this runtime executes.
func (r *Runtime) ContractRef() string { return r.ref }

func (r *Runtime) result(status, details string, failure string, pending map[string]any) *Result {
	res := &Result{
		Run: r.runID, Contract: r.contract.ID, Status: status,
		Goal:        map[string]any{"satisfied": status == "satisfied", "details": details},
		Invocations: r.invocations, LimitDecisions: r.decisions, Evidence: r.evidence,
		FinalState: deepCopy(r.world).(map[string]any), ContractRef: r.ref,
		PendingApproval: pending, Approvals: r.approvals, Budget: map[string]BudgetUse{},
		LedgerHead: r.ledgerHead(), Attestation: r.attest(status), Plan: r.planRecords(),
	}
	if failure != "" {
		res.Failure = &failure
	}
	if r.budget != nil {
		res.Budget = r.budget.report()
	}
	return res
}

func (r *Runtime) snapshot(status string, step int, pending map[string]any) map[string]any {
	inv := make([]any, len(r.invocations))
	for i, m := range r.invocations {
		inv[i] = m
	}
	dec := make([]any, len(r.decisions))
	for i, d := range r.decisions {
		dec[i] = d.model()
	}
	ev := make([]any, len(r.evidence))
	for i, e := range r.evidence {
		ev[i] = e.model()
	}
	ap := make([]any, len(r.approvals))
	for i, a := range r.approvals {
		ap[i] = a
	}
	var p any
	if pending != nil {
		p = pending
	}
	budget := map[string]any{}
	if r.budget != nil {
		budget = r.budget.state()
	}
	return map[string]any{
		"run_id": r.runID, "contract_ref": r.ref, "status": status, "step": step, "pending": p,
		"world_state": r.world, "invocations": inv, "limit_decisions": dec, "evidence": ev,
		"approvals": ap, "budget": budget, "ledger_head": r.ledgerHead(), "attestation": r.attestValue(status), "plan": r.planAny(),
	}
}

func (r *Runtime) planRecords() []map[string]any {
	if r.plan == nil {
		return []map[string]any{}
	}
	return r.plan
}

func (r *Runtime) planAny() []any {
	out := make([]any, len(r.plan))
	for i, p := range r.plan {
		out[i] = p
	}
	return out
}

// ledgerHead is the digest of the latest evidence, or the run's genesis.
func (r *Runtime) ledgerHead() string {
	if n := len(r.evidence); n > 0 {
		return r.evidence[n-1].Digest
	}
	return ledgerGenesis(r.ref, r.runID)
}

func asMaps(v any) []map[string]any {
	l, _ := v.([]any)
	out := make([]map[string]any, 0, len(l))
	for _, e := range l {
		if m, ok := e.(map[string]any); ok {
			out = append(out, m)
		}
	}
	return out
}

func strOf(v any) string { s, _ := v.(string); return s }

func (r *Runtime) restore(state map[string]any) error {
	world, _ := state["world_state"].(map[string]any)
	if world == nil {
		world = map[string]any{}
	}
	r.world = world
	r.invocations = asMaps(state["invocations"])
	r.decisions = nil
	for _, d := range asMaps(state["limit_decisions"]) {
		ld := LimitDecision{Effect: strOf(d["effect"]), Utility: strOf(d["utility"]), Reason: strOf(d["reason"]), Constraints: []string{}}
		if id, ok := d["limit_id"].(string); ok {
			ld.LimitID = &id
		}
		r.decisions = append(r.decisions, ld)
	}
	r.evidence = nil
	for _, e := range asMaps(state["evidence"]) {
		ev := Evidence{ID: strOf(e["id"]), Kind: strOf(e["kind"]), ObservedAt: strOf(e["observed_at"]), Digest: strOf(e["digest"]), Provenance: map[string]string{}}
		ev.Claim, _ = e["claim"].(map[string]any)
		ev.Source, _ = e["source"].(map[string]any)
		if p, ok := e["provenance"].(map[string]any); ok {
			for k, v := range p {
				ev.Provenance[k] = strOf(v)
			}
		}
		r.evidence = append(r.evidence, ev)
	}
	r.approvals = asMaps(state["approvals"])
	r.plan = asMaps(state["plan"])
	b, err := newBudgetAccount(r.contract, r.Clock)
	if err != nil {
		return err
	}
	bs, _ := state["budget"].(map[string]any)
	b.restore(bs)
	r.budget = b
	return nil
}

func (r *Runtime) actionDigest(kind string, step int, u *Utility, inputs map[string]any) string {
	return Digest(map[string]any{
		"contract": r.ref, "run": r.runID, "step": step, "kind": kind, "utility": u.ID, "inputs": inputs,
	})
}

// invocation is step, inputs and action digest of one invocation, recorded in
// its evidence source so a verifier can re-derive what an approval binds to.
func (r *Runtime) invocation(kind string, step int, u *Utility, opt *Options) map[string]any {
	in := inputsFor(opt, u.ID)
	out := map[string]any{"step": step, "inputs": in, "action": r.actionDigest(kind, step, u, in)}
	if n := len(r.invocations); n > 0 {
		if last := r.invocations[n-1]; last["utility"] == u.ID {
			if t, has := last["tokens"]; has {
				out["tokens"] = t
			}
		}
	}
	return out
}

func inputsFor(opt *Options, id string) map[string]any {
	if in := opt.Inputs[id]; in != nil {
		return in
	}
	return map[string]any{}
}

// Execute runs the contract from initialState. A fresh run starts a fresh
// budget account.
func (r *Runtime) Execute(initialState map[string]any, opt Options) *Result {
	r.world = map[string]any{}
	for k, v := range initialState {
		r.world[k] = deepCopy(v)
	}
	r.invocations, r.decisions, r.evidence, r.approvals, r.budget = nil, nil, nil, nil, nil
	return r.run(0, "", &opt)
}

// Resume continues a run that stopped with waiting_for_approval.
//
// The approval must name this runtime's exact contract (id@digest) and the
// exact pending action digest the run reported; anything else is an
// *ApprovalBindingError before any I/O, leaving the run waiting. An approval
// is single use: it is consumed and persisted before the action is sent. The
// run re-observes before acting, because the world may have changed.
func (r *Runtime) Resume(a Approval, opt Options) (*Result, error) {
	if opt.Store == nil {
		return nil, &ApprovalBindingError{"a run store is required to resume"}
	}
	state, err := opt.Store.Load(r.runID)
	if err != nil {
		return nil, err
	}
	if state == nil {
		return nil, &ApprovalBindingError{fmt.Sprintf("no persisted run '%s'", r.runID)}
	}
	pending, _ := state["pending"].(map[string]any)
	if strOf(state["status"]) != "waiting_for_approval" || pending == nil {
		return nil, &ApprovalBindingError{fmt.Sprintf("run '%s' is not waiting for approval (status %v)", r.runID, state["status"])}
	}
	if strOf(state["contract_ref"]) != r.ref {
		return nil, &ApprovalBindingError{"the contract differs from the one the run stopped under"}
	}
	if a.Contract != r.ref {
		return nil, &ApprovalBindingError{"approval is bound to another contract"}
	}
	if a.Action != strOf(pending["action"]) {
		return nil, &ApprovalBindingError{"approval is bound to another action"}
	}
	if a.Decision != "approved" && a.Decision != "denied" {
		return nil, &ApprovalBindingError{fmt.Sprintf("approval decision '%s' is neither approved nor denied", a.Decision)}
	}
	if err := r.resumeGate(state); err != nil {
		return nil, err
	}
	if err := r.restore(state); err != nil {
		return nil, err
	}
	model := a.Model()
	model["digest"] = Digest(a.Model())
	r.approvals = append(r.approvals, model)
	// The approval joins the ledger, so a pinned head covers it too.
	r.evidence = append(r.evidence, buildEvidence("approval", deepCopy(model).(map[string]any), a.Utility,
		r.runID, r.contract.ID, r.ref, r.ledgerHead(), nil))
	n, _ := toInt64(state["step"])
	step := int(n)

	if a.Decision != "approved" {
		reason := fmt.Sprintf("Approval denied by %s for %s", a.Approver, strOf(pending["utility"]))
		if err := opt.Store.Save(r.runID, r.snapshot("blocked", step, nil)); err != nil {
			return nil, err
		}
		return r.result("blocked", reason, reason, nil), nil
	}
	// Consume before acting: at most once, even if this process dies mid-call.
	if err := opt.Store.Save(r.runID, r.snapshot("resuming", step, nil)); err != nil {
		return nil, err
	}
	return r.run(step, strOf(pending["action"]), &opt), nil
}

type runFailure struct {
	blocked bool
	err     error
}

func (r *Runtime) run(startStep int, approvedAction string, opt *Options) *Result {
	maxSteps := opt.MaxSteps
	if maxSteps <= 0 {
		maxSteps = 5
	}
	step := startStep
	persist := func(status string, pending map[string]any) {
		if r.budget != nil {
			r.budget.pause()
		}
		if opt.Store != nil {
			_ = opt.Store.Save(r.runID, r.snapshot(status, step, pending))
		}
	}
	res, fail := r.loop(startStep, &step, approvedAction, opt, maxSteps, persist)
	if fail == nil {
		return res
	}
	if fail.blocked {
		persist("blocked", nil)
		return r.result("blocked", fail.err.Error(), fail.err.Error(), nil)
	}
	persist("failed", nil)
	return r.result("failed", "Execution failed: "+fail.err.Error(), fail.err.Error(), nil)
}

func (r *Runtime) loop(startStep int, stepp *int, approvedAction string, opt *Options, maxSteps int,
	persist func(string, map[string]any)) (*Result, *runFailure) {
	failed := func(err error) (*Result, *runFailure) { return nil, &runFailure{err: err} }
	blocked := func(err error) (*Result, *runFailure) { return nil, &runFailure{blocked: true, err: err} }

	// SACT: fail before any I/O.
	if err := Check(r.contract); err != nil {
		return failed(err)
	}
	var unprovenGoals []string
	for _, g := range r.contract.Goals {
		if IsUnprovenGoal(g.Expression) {
			unprovenGoals = append(unprovenGoals, g.ID)
		}
	}
	if len(unprovenGoals) > 0 {
		return blocked(&limitViolationError{"UNPROVEN: goal(s) " + strings.Join(unprovenGoals, ", ") + " are marked unproven; autonomous execution refused"})
	}
	if r.budget == nil {
		b, err := newBudgetAccount(r.contract, r.Clock)
		if err != nil {
			return failed(err)
		}
		r.budget = b
	}
	r.budget.start()

	var reads, mutations []*Utility
	for i := range r.contract.Utilities {
		u := &r.contract.Utilities[i]
		switch u.Type {
		case "read":
			reads = append(reads, u)
		case "mutation":
			mutations = append(mutations, u)
		}
	}

	// authorize returns a pending approval record when the run must stop.
	authorize := func(u *Utility, kind string, step int) (map[string]any, error) {
		d := Evaluate(r.contract, u)
		if d.Effect == EffectUnproven {
			r.decisions = append(r.decisions, d)
			return nil, &limitViolationError{"UNPROVEN: " + d.Reason + "; autonomous execution refused"}
		}
		if d.Effect == EffectApproval {
			action := r.actionDigest(kind, step, u, inputsFor(opt, u.ID))
			if approvedAction != "" && approvedAction == action {
				approvedAction = "" // single use
				d = LimitDecision{Effect: EffectAllow, Utility: u.ID, Reason: "Approved: approval bound to action " + action,
					LimitID: d.LimitID, Constraints: []string{}}
			} else {
				r.decisions = append(r.decisions, d)
				return map[string]any{
					"contract": r.ref, "action": action, "utility": u.ID, "kind": kind,
					"run": r.runID, "step": step, "reason": d.Reason,
				}, nil
			}
		}
		r.decisions = append(r.decisions, d)
		if d.Effect != EffectAllow {
			return nil, &limitViolationError{d.Reason}
		}
		return nil, nil
	}

	// invoke checks and charges the budget, binds and sends one call, and
	// enforces the declared responses. Budget As Type: checked before the
	// call, charged when attempted.
	invoke := func(u *Utility, kind string) (invocationResult, *runFailure) {
		if err := r.budget.check(u); err != nil {
			return invocationResult{}, &runFailure{blocked: true, err: err}
		}
		r.budget.charge(u)
		b, err := resolveBinding(u, opt)
		if err != nil {
			return invocationResult{}, &runFailure{err: err}
		}
		if rem, ok := r.budget.remaining(); ok {
			if rem < time.Millisecond {
				rem = time.Millisecond
			}
			if rem < b.timeout {
				b.timeout = rem
			}
		}
		res := b.execute(inputsFor(opt, u.ID))
		record := map[string]any{"utility": u.ID, "method": b.method, "path": b.path, "status_code": res.status, "type": kind}
		if tokens, reported := ReportedTokens(res.body); reported {
			record["tokens"] = tokens
			if r.budget != nil {
				r.budget.chargeTokens(tokens)
			}
		}
		var check *ResponseCheck
		if res.err == "" {
			c := CheckResponse(b.responses, res.status, res.body)
			check = &c
			record["response_valid"] = c.Valid
			record["response_schema_checked"] = c.SchemaChecked
			if c.Matched != nil {
				record["response_matched"] = *c.Matched
			} else {
				record["response_matched"] = nil
			}
			if len(c.Errors) > 0 {
				errs := make([]any, len(c.Errors))
				for i, e := range c.Errors {
					errs[i] = e
				}
				record["response_errors"] = errs
			}
		}
		r.invocations = append(r.invocations, record)
		if res.err != "" {
			return res, &runFailure{err: fmt.Errorf("%s failed for %s: %s", kind, u.ID, res.err)}
		}
		if !check.Valid {
			return res, &runFailure{err: fmt.Errorf("%s response from %s violates its declared responses: %s",
				kind, u.ID, strings.Join(check.Errors, "; "))}
		}
		return res, nil
	}

	wait := func(pending map[string]any) (*Result, *runFailure) {
		persist("waiting_for_approval", pending)
		return r.result("waiting_for_approval", strOf(pending["reason"]), "", pending), nil
	}

	observedSinceMutation := false
	var lastObservation map[string]any

	for step := startStep; step <= maxSteps; step++ {
		*stepp = step
		// Observe. Every READ Utility, in declaration order, before the Goals are
		// judged; each observation is authorized, budgeted and recorded like any
		// other invocation and the merged state is the claim of the last one.
		for _, reader := range reads {
			pending, err := authorize(reader, "observation", step)
			if err != nil {
				return blocked(err)
			}
			if pending != nil {
				return wait(pending)
			}
			res, f := invoke(reader, "observation")
			if f != nil {
				return nil, f
			}
			if body, ok := res.body.(map[string]any); ok {
				for k, v := range body {
					r.world[k] = v
				}
			}
			r.evidence = append(r.evidence, buildEvidence("state_observation", deepCopy(r.world).(map[string]any),
				reader.ID, r.runID, r.contract.ID, r.ref, r.ledgerHead(), r.invocation("observation", step, reader, opt)))
			observedSinceMutation = true
			valid, _ := r.invocations[len(r.invocations)-1]["response_valid"].(bool)
			checked, _ := r.invocations[len(r.invocations)-1]["response_schema_checked"].(bool)
			valid = valid && checked // fail closed: no declared body schema cannot be evaluated
			lastObservation = map[string]any{
				"status": res.status, "schema": map[string]any{"valid": valid},
				"utility": reader.ID, "evidence": r.evidence[len(r.evidence)-1].Digest,
			}
		}

		// Evaluate. An expression outside the language is never true.
		goalsTrue := true
		for _, g := range r.contract.Goals {
			if ok, err := EvaluateGoal(g.Expression, r.world); err != nil || !ok {
				goalsTrue = false
				break
			}
		}
		if goalsTrue {
			// Evidence-Backed Completion: judged only on state re-observed
			// after the last mutation, and only if the evidence policy holds.
			if !observedSinceMutation || lastObservation == nil {
				return failed(errors.New("Goals hold only on state that was not re-observed after the last mutation"))
			}
			checks, unmet := r.checkEvidence(lastObservation)
			r.evidence = append(r.evidence, buildEvidence("evidence_check",
				// The response facts the assertions read travel with the check, so
				// Verify can re-judge them offline.
				map[string]any{"observation": lastObservation["evidence"], "response": lastObservation, "requirements": checks},
				strOf(lastObservation["utility"]), r.runID, r.contract.ID, r.ref, r.ledgerHead(), nil))
			if len(unmet) > 0 {
				return failed(fmt.Errorf("Goals hold but the evidence policy is unmet: %v", unmet))
			}
			persist("satisfied", nil)
			return r.result("satisfied", "All contract goals met with required evidence", "", nil), nil
		}
		if step == maxSteps {
			break
		}

		// Propose: ask the planner for the next valid action from the permitted
		// menu. When the Limits permit no mutation, the first is authorized anyway
		// so the Limit that denies it ends the run: the deny, not the planner.
		if len(mutations) == 0 {
			return failed(errors.New("No mutation utilities available to resolve unsatisfied goals."))
		}
		proposed, pf := r.propose(step, mutations, opt)
		if pf != nil {
			return nil, pf
		}

		// Authorize: deterministic; no mode overrides the decision.
		pending, err := authorize(proposed, "mutation", step)
		if err != nil {
			return blocked(err)
		}
		if pending != nil {
			return wait(pending)
		}

		// Execute.
		res, f := invoke(proposed, "mutation")
		if f != nil {
			return nil, f
		}
		observedSinceMutation = false
		r.evidence = append(r.evidence, buildEvidence("mutation_action",
			map[string]any{"utility": proposed.ID, "status_code": res.status, "response": res.body},
			proposed.ID, r.runID, r.contract.ID, r.ref, r.ledgerHead(), r.invocation("mutation", step, proposed, opt)))
	}
	return failed(errors.New("Max steps reached without goal satisfaction."))
}

// checkEvidence evaluates the policy's required assertions against the
// re-observed state plus the observation's own response facts.
func (r *Runtime) checkEvidence(observation map[string]any) ([]any, []string) {
	ctx := map[string]any{}
	for k, v := range r.world {
		ctx[k] = v
	}
	ctx["response"] = observation
	var required map[string]bool
	if r.contract.EvidenceRequired != nil {
		required = map[string]bool{}
		for _, id := range r.contract.EvidenceRequired {
			required[id] = true
		}
	}
	checks := []any{}
	var unmet []string
	for _, req := range r.contract.EvidenceRequirements {
		if required != nil && !required[req.ID] {
			continue
		}
		passed, err := EvaluateGoal(req.Assertion, ctx)
		passed = passed && err == nil
		checks = append(checks, map[string]any{"id": req.ID, "assertion": req.Assertion, "passed": passed})
		if !passed {
			unmet = append(unmet, req.ID)
		}
	}
	return checks, unmet
}

// resumeGate refuses, before any I/O, a snapshot this runtime cannot continue
// as one record: evidence that is not a list of items in this runtime's
// evidence format, or a step or budget counter that is not an integer.
func (r *Runtime) resumeGate(state map[string]any) error {
	items, ok := state["evidence"].([]any)
	if !ok {
		return &ApprovalBindingError{fmt.Sprintf("run '%s' has no evidence list; it cannot be resumed. Re-run the contract.", r.runID)}
	}
	for _, item := range items {
		e, _ := item.(map[string]any)
		p, _ := e["provenance"].(map[string]any)
		if f, isStr := p["evidence_format"].(string); !isStr || f != EvidenceFormat {
			return &ApprovalBindingError{fmt.Sprintf("run '%s' was recorded in evidence format %v; this runtime writes format %s and will not mix them in one record. Re-run the contract.", r.runID, p["evidence_format"], EvidenceFormat)}
		}
	}
	counters := []any{state["step"]}
	if b, isMap := state["budget"].(map[string]any); isMap {
		for _, k := range []string{"calls", "spend", "elapsed_ms"} {
			if v, has := b[k]; has {
				counters = append(counters, v)
			}
		}
	} else if state["budget"] != nil {
		counters = append(counters, state["budget"])
	}
	for _, v := range counters {
		if !isJSONInt(v) {
			return &ApprovalBindingError{fmt.Sprintf("run '%s' has a step or budget counter that is not an integer: %v", r.runID, v)}
		}
	}
	return nil
}

// isJSONInt is an integer as the reference runtime's json.loads yields one:
// an integer literal, never a float, string, boolean or null.
func isJSONInt(v any) bool {
	switch x := v.(type) {
	case json.Number:
		n, ok := parsePyNum(string(x))
		return ok && n.isInt
	case int, int64:
		return true
	}
	return false
}

// propose builds the menu, asks the planner and records the decision; it
// fails closed on a choice off the menu or no choice at all.
func (r *Runtime) propose(step int, mutations []*Utility, opt *Options) (*Utility, *runFailure) {
	unmet := [][2]string{}
	unmetIDs := []any{}
	for _, g := range r.contract.Goals {
		if ok, err := EvaluateGoal(g.Expression, r.world); err != nil || !ok {
			unmet = append(unmet, [2]string{g.ID, g.Expression})
			unmetIDs = append(unmetIDs, g.ID)
		}
	}
	history := []string{}
	for _, inv := range r.invocations {
		if inv["type"] == "mutation" {
			if id, ok := inv["utility"].(string); ok {
				history = append(history, id)
			}
		}
	}
	menu := BuildMenu(r.contract, mutations, func(u *Utility) string { return Evaluate(r.contract, u).Effect }, unmet, history)
	if len(menu) == 0 {
		return mutations[0], nil
	}
	planner := r.Planner
	if planner == nil {
		planner = GoalDirectedPlanner{}
	}
	view := PlanView{ContractRef: r.ref, Step: step, State: deepCopy(r.world).(map[string]any), UnmetGoals: unmet, Menu: menu, History: history}
	proposal := planner.Propose(view)
	menuAny := make([]any, len(menu))
	for i, c := range menu {
		menuAny[i] = c.summary()
	}
	var choice any
	rationale := ""
	if proposal != nil {
		choice, rationale = proposal.Utility, proposal.Rationale
	}
	record := map[string]any{
		"step": int64(step), "planner": planner.Name(), "unmet_goals": unmetIDs, "menu": menuAny,
		"choice": choice, "rationale": rationale,
	}
	body := map[string]any{"contract": r.ref, "run": r.runID}
	for k, v := range record {
		body[k] = v
	}
	record["digest"] = Digest(body)
	r.plan = append(r.plan, record)
	if proposal == nil {
		return nil, &runFailure{err: fmt.Errorf("Planner '%s' proposed no action for unmet goals %v", planner.Name(), unmetIDs)}
	}
	for _, c := range menu {
		if c.Utility.ID == proposal.Utility {
			return c.Utility, nil
		}
	}
	return nil, &runFailure{err: fmt.Errorf("Planner proposed '%s', which is not a permitted action; nothing was sent", proposal.Utility)}
}
