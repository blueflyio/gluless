package gluless

// Authority surface: what a contract could do, decided statically from the
// same Evaluate the runtime uses. Output is byte-identical to the Python
// `gluless surface` renderer for the same contract; tests pin that.

import (
	"fmt"
	"sort"
	"strings"
)

var effectOrder = []string{"none", "read", "create", "update", "delete", "external_message", "financial", "privilege_change", "infrastructure", "unknown"}

func effectRank(e string) int {
	for i, v := range effectOrder {
		if v == e {
			return i
		}
	}
	return len(effectOrder)
}

func isMutating(effect string) bool { return effect != "none" && effect != "read" }

// SurfaceEntry is one Utility's line in the report.
type SurfaceEntry struct {
	Utility   string  `json:"utility"`
	Type      string  `json:"type"`
	Effect    string  `json:"effect"`
	Decision  string  `json:"decision"`
	LimitID   *string `json:"limit_id"`
	ByDefault bool    `json:"by_default"`
	Cost      *int64  `json:"cost"`
	Transport string  `json:"transport"`
}

// Surface is the static authority report of one contract.
type Surface struct {
	Contract         string
	ContractRef      string
	Valid            bool
	Violations       []string
	Entries          []SurfaceEntry
	Budgets          map[string]int64
	Goals            []string
	EvidenceRequired []string
}

func transportOf(u *Utility) string {
	t := u.Transport
	switch t.Type {
	case "openapi":
		return strings.TrimRight("openapi "+t.Method+" "+t.Path, " ")
	case "mcp", "a2a":
		return strings.TrimRight(t.Type+" "+t.Path, " ")
	}
	if t.Type == "" {
		return "unresolved"
	}
	return t.Type
}

// ComputeSurface derives the report. It performs no I/O.
func ComputeSurface(c *Contract) Surface {
	var violations []string
	for _, v := range Validate(c) {
		violations = append(violations, v.Code+": "+v.Message)
	}
	budgets, err := Budgets(c)
	if err != nil {
		budgets = map[string]int64{}
		violations = append(violations, "budget: "+err.Error())
	}
	idx := make([]int, len(c.Utilities))
	for i := range idx {
		idx[i] = i
	}
	sort.SliceStable(idx, func(a, b int) bool { return c.Utilities[idx[a]].ID < c.Utilities[idx[b]].ID })
	entries := make([]SurfaceEntry, 0, len(idx))
	for _, i := range idx {
		u := &c.Utilities[i]
		d := Evaluate(c, u)
		entries = append(entries, SurfaceEntry{
			Utility: u.ID, Type: u.Type, Effect: u.SideEffects, Decision: d.Effect,
			LimitID: d.LimitID, ByDefault: d.LimitID == nil, Cost: u.Cost, Transport: transportOf(u),
		})
	}
	var required []string
	if c.EvidenceRequired != nil {
		required = append(required, c.EvidenceRequired...)
	} else {
		for _, r := range c.EvidenceRequirements {
			required = append(required, r.ID)
		}
	}
	goals := make([]string, 0, len(c.Goals))
	for _, g := range c.Goals {
		goals = append(goals, g.Expression)
	}
	return Surface{Contract: c.ID, ContractRef: c.Ref(), Valid: len(violations) == 0, Violations: violations,
		Entries: entries, Budgets: budgets, Goals: goals, EvidenceRequired: required}
}

func (s Surface) byDecision(d string) []SurfaceEntry {
	var out []SurfaceEntry
	for _, e := range s.Entries {
		if e.Decision == d {
			out = append(out, e)
		}
	}
	return out
}

// AutonomousMutations are mutations no human sees before they run.
func (s Surface) AutonomousMutations() []SurfaceEntry {
	var out []SurfaceEntry
	for _, e := range s.Entries {
		if e.Decision == EffectAllow && isMutating(e.Effect) {
			out = append(out, e)
		}
	}
	return out
}

// WorstAutonomousEffect is the most consequential effect class the planner may run unattended; "" when none.
func (s Surface) WorstAutonomousEffect() string {
	worst := ""
	for _, e := range s.AutonomousMutations() {
		if worst == "" || effectRank(e.Effect) > effectRank(worst) {
			worst = e.Effect
		}
	}
	return worst
}

// Lines renders the operator report, identical to the Python renderer.
func (s Surface) Lines() []string {
	valid := "FAIL"
	if s.Valid {
		valid = "PASS"
	}
	out := []string{"CONTRACT=" + s.Contract, "CONTRACT_REF=" + s.ContractRef, "CONTRACT_VALID=" + valid}
	for _, v := range s.Violations {
		out = append(out, "VIOLATION="+v)
	}
	allow, appr, deny := s.byDecision(EffectAllow), s.byDecision(EffectApproval), s.byDecision(EffectDeny)
	unproven := s.byDecision(EffectUnproven)
	unprovenGoals := 0
	for _, g := range s.Goals {
		if IsUnprovenGoal(g) {
			unprovenGoals++
		}
	}
	surfaceLine := fmt.Sprintf("SURFACE utilities=%d allow=%d approval=%d deny=%d", len(s.Entries), len(allow), len(appr), len(deny))
	if len(unproven) > 0 {
		surfaceLine += fmt.Sprintf(" unproven=%d", len(unproven))
	}
	out = append(out, surfaceLine)
	if len(unproven) > 0 || unprovenGoals > 0 {
		parts := []string{}
		if unprovenGoals > 0 {
			parts = append(parts, fmt.Sprintf("%d goal(s)", unprovenGoals))
		}
		if len(unproven) > 0 {
			parts = append(parts, fmt.Sprintf("%d utility(ies)", len(unproven)))
		}
		out = append(out, "UNPROVEN autonomous execution refused: "+strings.Join(parts, ", "))
	}
	line := fmt.Sprintf("AUTONOMOUS_MUTATIONS=%d", len(s.AutonomousMutations()))
	if w := s.WorstAutonomousEffect(); w != "" {
		line += " worst_effect=" + w
	}
	out = append(out, line)
	dims := make([]string, 0, len(s.Budgets))
	for d := range s.Budgets {
		dims = append(dims, d)
	}
	sort.Strings(dims)
	for _, d := range dims {
		out = append(out, fmt.Sprintf("BUDGET %s<=%d", d, s.Budgets[d]))
	}
	if len(dims) == 0 {
		out = append(out, "BUDGET none")
	}
	for _, grp := range []struct {
		title   string
		entries []SurfaceEntry
	}{{"ALLOW", allow}, {"APPROVAL", appr}, {"DENY", deny}, {"UNPROVEN", unproven}} {
		if grp.title == "UNPROVEN" && len(grp.entries) == 0 {
			continue
		}
		out = append(out, fmt.Sprintf("%s (%d)", grp.title, len(grp.entries)))
		es := append([]SurfaceEntry(nil), grp.entries...)
		sort.SliceStable(es, func(a, b int) bool {
			ra, rb := effectRank(es[a].Effect), effectRank(es[b].Effect)
			if ra != rb {
				return ra < rb
			}
			return es[a].Utility < es[b].Utility
		})
		for _, e := range es {
			how := "default"
			if e.LimitID != nil {
				how = "limit=" + *e.LimitID
			}
			cost := ""
			if e.Cost != nil {
				cost = fmt.Sprintf(" cost=%d", *e.Cost)
			}
			out = append(out, fmt.Sprintf("  %-16s %-48s %s%s  [%s]", e.Effect, e.Utility, how, cost, e.Transport))
		}
	}
	if len(s.Goals) > 0 {
		// Verbatim, one per line, newlines escaped: whitespace is significant.
		for _, g := range s.Goals {
			out = append(out, "GOAL "+strings.ReplaceAll(strings.ReplaceAll(g, `\`, `\\`), "\n", `\n`))
		}
	} else {
		out = append(out, "GOALS none")
	}
	if len(s.EvidenceRequired) > 0 {
		out = append(out, "EVIDENCE_REQUIRED "+strings.Join(s.EvidenceRequired, ", "))
	} else {
		out = append(out, "EVIDENCE_REQUIRED none")
	}
	return out
}
