package gluless

import (
	"errors"
	"fmt"
	"strings"
)

// Violation is one static (SACT) violation with a stable code.
type Violation struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

// ContractInvalidError carries every static violation of a contract.
type ContractInvalidError struct{ Violations []Violation }

func (e *ContractInvalidError) Error() string {
	parts := make([]string, len(e.Violations))
	for i, v := range e.Violations {
		parts[i] = v.Code + ": " + v.Message
	}
	return strings.Join(parts, "; ")
}

// categoryWords name a class rather than a capability; a category may
// legitimately be empty ("deny financial" as a guard rail).
func isCategoryWord(s string) bool {
	for _, w := range append(append([]string{}, SideEffects...), UtilityTypes...) {
		if s == w {
			return true
		}
	}
	return false
}

func selectorMatchesAnything(selector string, c *Contract) bool {
	s := strings.ToLower(strings.TrimSpace(selector))
	if s == "*" || isCategoryWord(s) {
		return true
	}
	for i := range c.Utilities {
		if Matches(selector, &c.Utilities[i]) {
			return true
		}
	}
	return false
}

// Validate returns every semantic violation in a structurally valid contract.
func Validate(c *Contract) []Violation {
	var out []Violation
	for _, u := range c.Utilities {
		if u.Transport.Type == "unresolved" || u.Transport.Method == "" {
			out = append(out, Violation{"utility.unresolved", fmt.Sprintf("utility '%s' is not bound to a capability source", u.ID)})
		}
		if (u.Type == "read" || u.Type == "stream") && u.SideEffects != "none" && u.SideEffects != "read" {
			out = append(out, Violation{"utility.effect_type_mismatch",
				fmt.Sprintf("utility '%s' is typed %s but declares side effect '%s'", u.ID, u.Type, u.SideEffects)})
		}
	}
	for _, l := range c.Limits {
		effect, selector, err := ParseRule(l.ActionPattern)
		if err != nil {
			out = append(out, Violation{"limit.unparseable", fmt.Sprintf("limit '%s': %s", l.ID, err)})
			continue
		}
		if effect != effectBudget && !selectorMatchesAnything(selector, c) {
			out = append(out, Violation{"limit.selector_unmatched", fmt.Sprintf("limit '%s' (%s) names no declared utility", l.ID, l.ActionPattern)})
		}
	}
	if _, err := Budgets(c); err != nil {
		var conflict *budgetConflictError
		if errors.As(err, &conflict) {
			out = append(out, Violation{"budget.conflict", err.Error()})
		}
	}
	for _, g := range c.Goals {
		if _, err := ParseGoal(g.Expression); err != nil {
			out = append(out, Violation{"goal.unparseable", fmt.Sprintf("goal '%s': %s", g.ID, err)})
		}
	}
	for _, e := range c.EvidenceRequirements {
		if _, err := ParseGoal(e.Assertion); err != nil {
			out = append(out, Violation{"evidence.unparseable", fmt.Sprintf("evidence requirement '%s': %s", e.ID, err)})
		}
	}
	return out
}

// Check returns a *ContractInvalidError if the contract has any violation.
func Check(c *Contract) error {
	if v := Validate(c); len(v) > 0 {
		return &ContractInvalidError{v}
	}
	return nil
}

// ValidateDocument validates a serialized IR document: structural layer,
// then semantic layer.
func ValidateDocument(data []byte) []Violation {
	c, violations := DecodeContract(data)
	if violations != nil {
		return violations
	}
	return Validate(c)
}
