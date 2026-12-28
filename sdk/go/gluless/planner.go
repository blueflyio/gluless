package gluless

// Planning: the next valid action. Mirrors sdk/python/gluless/planner.py so
// the plan records (and their digests) of the two runtimes are identical.
//
// The runtime builds a menu of permitted mutations (denied ones are never
// offered), the planner picks one, and the decision is recorded with the menu
// it was given, digest-bound to the contract and run. The goal-directed
// planner ranks by: not yet tried in this run; goal relevance; needs no
// approval; declaration order. Same contract, same observations, same choice.

import (
	"fmt"
	"strings"
)

// Candidate is one permitted next action as offered to a planner.
type Candidate struct {
	Utility   *Utility
	Authority string // EffectAllow | EffectApproval
	Index     int
	Tried     int
	Relevance int
}

func (c Candidate) summary() map[string]any {
	return map[string]any{
		"utility": c.Utility.ID, "authority": c.Authority, "side_effects": c.Utility.SideEffects,
		"tried": int64(c.Tried), "relevance": int64(c.Relevance),
	}
}

// PlanView is everything a planner may see.
type PlanView struct {
	ContractRef string
	Step        int
	State       map[string]any
	UnmetGoals  [][2]string // (goal id, expression)
	Menu        []Candidate
	History     []string
}

// Proposal is a planner's answer: a utility id from the menu and why.
type Proposal struct {
	Utility   string
	Rationale string
}

// Planner chooses the next mutation. nil means "no action".
type Planner interface {
	Name() string
	Propose(view PlanView) *Proposal
}

// FirstPlanner: the first permitted mutation in declaration order.
type FirstPlanner struct{}

func (FirstPlanner) Name() string { return "first" }
func (FirstPlanner) Propose(v PlanView) *Proposal {
	if len(v.Menu) == 0 {
		return nil
	}
	return &Proposal{v.Menu[0].Utility.ID, "first permitted mutation in declaration order"}
}

// GoalDirectedPlanner: the smallest valid path, deterministically.
type GoalDirectedPlanner struct{}

func (GoalDirectedPlanner) Name() string { return "goal-directed" }
func (GoalDirectedPlanner) Propose(v PlanView) *Proposal {
	if len(v.Menu) == 0 {
		return nil
	}
	best := v.Menu[0]
	less := func(a, b Candidate) bool {
		if a.Tried != b.Tried {
			return a.Tried < b.Tried
		}
		if a.Relevance != b.Relevance {
			return a.Relevance > b.Relevance
		}
		aApp, bApp := a.Authority != EffectAllow, b.Authority != EffectAllow
		if aApp != bApp {
			return !aApp
		}
		return a.Index < b.Index
	}
	for _, c := range v.Menu[1:] {
		if less(c, best) {
			best = c
		}
	}
	tried := "untried"
	if best.Tried > 0 {
		tried = fmt.Sprintf("tried %dx", best.Tried)
	}
	approval := "no approval needed"
	if best.Authority != EffectAllow {
		approval = "approval required"
	}
	return &Proposal{best.Utility.ID, strings.Join([]string{tried, fmt.Sprintf("relevance %d", best.Relevance), approval}, ", ")}
}

// GoalPaths lists the dotted paths an expression reads, outermost first.
func GoalPaths(expression string) [][]string {
	preds, err := ParseGoal(expression)
	if err != nil {
		return nil
	}
	out := [][]string{}
	for _, p := range preds {
		out = append(out, p.path)
	}
	return out
}

func successSchemas(u *Utility) []map[string]any {
	out := []map[string]any{}
	for key, schema := range u.Transport.Responses {
		k := strings.ToUpper(key)
		sm, isMap := schema.(map[string]any)
		if !isMap {
			continue
		}
		if k == "2XX" || (len(k) == 3 && k[0] == '2' && isDigits(k)) {
			out = append(out, sm)
		}
	}
	return out
}

func isDigits(s string) bool {
	for _, ch := range s {
		if ch < '0' || ch > '9' {
			return false
		}
	}
	return s != ""
}

func schemaProperties(schema map[string]any) map[string]any {
	props := map[string]any{}
	if p, ok := schema["properties"].(map[string]any); ok {
		for k, v := range p {
			props[k] = v
		}
	}
	for _, comb := range []string{"allOf", "anyOf", "oneOf"} {
		subs, _ := schema[comb].([]any)
		for _, sub := range subs {
			if sm, ok := sub.(map[string]any); ok {
				for k, v := range schemaProperties(sm) {
					props[k] = v
				}
			}
		}
	}
	return props
}

func schemaCovers(schema map[string]any, path []string) int {
	depth := 0
	var node any = schema
	for _, part := range path {
		nm, ok := node.(map[string]any)
		if !ok {
			break
		}
		props := schemaProperties(nm)
		next, has := props[part]
		if !has {
			break
		}
		node = next
		depth++
	}
	return depth
}

// GoalRelevance: 2 per unmet-Goal path the success schema declares in full, 1 for a leading match.
func GoalRelevance(u *Utility, unmet [][2]string) int {
	schemas := successSchemas(u)
	if len(schemas) == 0 {
		return 0
	}
	score := 0
	for _, g := range unmet {
		for _, path := range GoalPaths(g[1]) {
			best := 0
			for _, s := range schemas {
				if c := schemaCovers(s, path); c > best {
					best = c
				}
			}
			if best == len(path) {
				score += 2
			} else if best > 0 {
				score++
			}
		}
	}
	return score
}

// BuildMenu lists the permitted next actions; denied utilities are left out.
func BuildMenu(c *Contract, mutations []*Utility, authority func(*Utility) string, unmet [][2]string, history []string) []Candidate {
	order := map[string]int{}
	for i := range c.Utilities {
		order[c.Utilities[i].ID] = i
	}
	menu := []Candidate{}
	for _, u := range mutations {
		effect := authority(u)
		if effect != EffectAllow && effect != EffectApproval {
			continue
		}
		tried := 0
		for _, h := range history {
			if h == u.ID {
				tried++
			}
		}
		menu = append(menu, Candidate{Utility: u, Authority: effect, Index: order[u.ID], Tried: tried, Relevance: GoalRelevance(u, unmet)})
	}
	return menu
}
