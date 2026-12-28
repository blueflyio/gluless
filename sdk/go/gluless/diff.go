package gluless

// Authority diff: the Contract Decision Record between two contracts, computed
// over their authority surfaces. Mirrors sdk/python/gluless/diff.py and renders
// byte-identical lines.

import (
	"fmt"
	"sort"
	"strings"
)

var decisionRank = map[string]int{"deny": 0, "unproven": 0, "approval_required": 1, "allow": 2}

// UtilityChange is one Utility added, removed or changed between the sides.
type UtilityChange struct {
	Utility string        `json:"utility"`
	Kind    string        `json:"kind"` // added | removed | changed
	Before  *SurfaceEntry `json:"before"`
	After   *SurfaceEntry `json:"after"`
	Widens  bool          `json:"widens"`
}

// Fields lists the entry fields that differ, in the reference order.
func (c UtilityChange) Fields() []string {
	if c.Before == nil || c.After == nil {
		return []string{}
	}
	out := []string{}
	b, a := c.Before, c.After
	if b.Decision != a.Decision {
		out = append(out, "decision")
	}
	if b.Effect != a.Effect {
		out = append(out, "effect")
	}
	if b.Type != a.Type {
		out = append(out, "type")
	}
	if pyOptStr(b.LimitID) != pyOptStr(a.LimitID) {
		out = append(out, "limit_id")
	}
	if pyOptInt(b.Cost) != pyOptInt(a.Cost) {
		out = append(out, "cost")
	}
	if b.Transport != a.Transport {
		out = append(out, "transport")
	}
	return out
}

func pyOptStr(s *string) string {
	if s == nil {
		return "None"
	}
	return *s
}

func pyOptInt(i *int64) string {
	if i == nil {
		return "None"
	}
	return fmt.Sprintf("%d", *i)
}

// BudgetChange is a ceiling that moved; nil means absent on that side.
type BudgetChange struct {
	Before *int64
	After  *int64
}

// AuthorityDiff is the Contract Decision Record.
type AuthorityDiff struct {
	BeforeRef, AfterRef            string
	BeforeValid, AfterValid        bool
	Utilities                      []UtilityChange
	Budgets                        map[string]BudgetChange
	GoalsAdded, GoalsRemoved       []string
	EvidenceAdded, EvidenceRemoved []string
}

// Widening lists the changes where authority grew.
func (d AuthorityDiff) Widening() []UtilityChange {
	out := []UtilityChange{}
	for _, c := range d.Utilities {
		if c.Widens {
			out = append(out, c)
		}
	}
	return out
}

// Changed is true when anything in authority terms differs.
func (d AuthorityDiff) Changed() bool {
	return len(d.Utilities) > 0 || len(d.Budgets) > 0 || len(d.GoalsAdded) > 0 || len(d.GoalsRemoved) > 0 ||
		len(d.EvidenceAdded) > 0 || len(d.EvidenceRemoved) > 0
}

func widens(before, after *string) bool {
	if after == nil {
		return false
	}
	if before == nil {
		return *after != "deny"
	}
	return decisionRank[*after] > decisionRank[*before]
}

func entryEqual(a, b SurfaceEntry) bool {
	return a.Utility == b.Utility && a.Type == b.Type && a.Effect == b.Effect && a.Decision == b.Decision &&
		pyOptStr(a.LimitID) == pyOptStr(b.LimitID) && a.ByDefault == b.ByDefault && pyOptInt(a.Cost) == pyOptInt(b.Cost) &&
		a.Transport == b.Transport
}

// DiffSurfaces computes the record between two surfaces.
func DiffSurfaces(before, after Surface) AuthorityDiff {
	d := AuthorityDiff{BeforeRef: before.ContractRef, AfterRef: after.ContractRef,
		BeforeValid: before.Valid, AfterValid: after.Valid, Budgets: map[string]BudgetChange{}}
	bBy := map[string]SurfaceEntry{}
	aBy := map[string]SurfaceEntry{}
	ids := map[string]bool{}
	for _, e := range before.Entries {
		bBy[e.Utility] = e
		ids[e.Utility] = true
	}
	for _, e := range after.Entries {
		aBy[e.Utility] = e
		ids[e.Utility] = true
	}
	sorted := make([]string, 0, len(ids))
	for id := range ids {
		sorted = append(sorted, id)
	}
	sort.Strings(sorted)
	for _, id := range sorted {
		b, hasB := bBy[id]
		a, hasA := aBy[id]
		switch {
		case !hasB:
			ac := a
			d.Utilities = append(d.Utilities, UtilityChange{id, "added", nil, &ac, widens(nil, &ac.Decision)})
		case !hasA:
			bc := b
			d.Utilities = append(d.Utilities, UtilityChange{id, "removed", &bc, nil, false})
		case !entryEqual(b, a):
			bc, ac := b, a
			d.Utilities = append(d.Utilities, UtilityChange{id, "changed", &bc, &ac, widens(&bc.Decision, &ac.Decision)})
		}
	}
	dims := map[string]bool{}
	for k := range before.Budgets {
		dims[k] = true
	}
	for k := range after.Budgets {
		dims[k] = true
	}
	for dim := range dims {
		bv, hasB := before.Budgets[dim]
		av, hasA := after.Budgets[dim]
		if hasB != hasA || bv != av {
			ch := BudgetChange{}
			if hasB {
				v := bv
				ch.Before = &v
			}
			if hasA {
				v := av
				ch.After = &v
			}
			d.Budgets[dim] = ch
		}
	}
	d.GoalsRemoved = notIn(before.Goals, after.Goals)
	d.GoalsAdded = notIn(after.Goals, before.Goals)
	d.EvidenceRemoved = notIn(before.EvidenceRequired, after.EvidenceRequired)
	d.EvidenceAdded = notIn(after.EvidenceRequired, before.EvidenceRequired)
	return d
}

func notIn(from, in []string) []string {
	out := []string{}
	for _, x := range from {
		found := false
		for _, y := range in {
			if x == y {
				found = true
				break
			}
		}
		if !found {
			out = append(out, x)
		}
	}
	return out
}

// Diff computes the record between two contracts.
func Diff(before, after *Contract) AuthorityDiff {
	return DiffSurfaces(ComputeSurface(before), ComputeSurface(after))
}

func escapeLine(s string) string {
	return strings.ReplaceAll(strings.ReplaceAll(s, `\`, `\\`), "\n", `\n`)
}

func optCeiling(v *int64) string {
	if v == nil {
		return "none"
	}
	return fmt.Sprintf("%d", *v)
}

func fieldValue(e *SurfaceEntry, name string) string {
	switch name {
	case "decision":
		return e.Decision
	case "effect":
		return e.Effect
	case "type":
		return e.Type
	case "limit_id":
		return pyOptStr(e.LimitID)
	case "cost":
		return pyOptInt(e.Cost)
	case "transport":
		return e.Transport
	}
	return ""
}

// Lines renders the Contract Decision Record, byte-identical to the reference.
func (d AuthorityDiff) Lines() []string {
	yes := func(b bool, t, f string) string {
		if b {
			return t
		}
		return f
	}
	out := []string{
		"BEFORE=" + d.BeforeRef,
		"AFTER=" + d.AfterRef,
		"BEFORE_VALID=" + yes(d.BeforeValid, "PASS", "FAIL"),
		"AFTER_VALID=" + yes(d.AfterValid, "PASS", "FAIL"),
		"CHANGED=" + yes(d.Changed(), "YES", "NO"),
		fmt.Sprintf("WIDENING=%d", len(d.Widening())),
	}
	changes := append([]UtilityChange(nil), d.Utilities...)
	sort.SliceStable(changes, func(i, j int) bool {
		if changes[i].Widens != changes[j].Widens {
			return changes[i].Widens
		}
		return changes[i].Utility < changes[j].Utility
	})
	for _, c := range changes {
		flag := ""
		if c.Widens {
			flag = "WIDENS "
		}
		switch c.Kind {
		case "added":
			a := c.After
			out = append(out, fmt.Sprintf("%sADDED    %-48s %-17s %-16s [%s]", flag, c.Utility, a.Decision, a.Effect, a.Transport))
		case "removed":
			b := c.Before
			out = append(out, fmt.Sprintf("%sREMOVED  %-48s %-17s %-16s [%s]", flag, c.Utility, b.Decision, b.Effect, b.Transport))
		default:
			parts := []string{}
			for _, name := range c.Fields() {
				parts = append(parts, fmt.Sprintf("%s %s->%s", name, fieldValue(c.Before, name), fieldValue(c.After, name)))
			}
			out = append(out, fmt.Sprintf("%sCHANGED  %-48s %s", flag, c.Utility, strings.Join(parts, "; ")))
		}
	}
	dims := make([]string, 0, len(d.Budgets))
	for k := range d.Budgets {
		dims = append(dims, k)
	}
	sort.Strings(dims)
	for _, dim := range dims {
		ch := d.Budgets[dim]
		out = append(out, fmt.Sprintf("BUDGET   %s %s->%s", dim, optCeiling(ch.Before), optCeiling(ch.After)))
	}
	for _, g := range d.GoalsRemoved {
		out = append(out, "GOAL-    "+escapeLine(g))
	}
	for _, g := range d.GoalsAdded {
		out = append(out, "GOAL+    "+escapeLine(g))
	}
	for _, e := range d.EvidenceRemoved {
		out = append(out, "EVIDENCE- "+e)
	}
	for _, e := range d.EvidenceAdded {
		out = append(out, "EVIDENCE+ "+e)
	}
	return out
}
