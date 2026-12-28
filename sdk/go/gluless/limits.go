package gluless

import (
	"fmt"
	"math"
	"regexp"
	"strconv"
	"strings"
)

// Limit effects.
const (
	EffectAllow    = "allow"
	EffectDeny     = "deny"
	EffectApproval = "approval_required"
	// EffectUnproven is a marker, not a decision: the selected Utilities may not run autonomously.
	EffectUnproven = "unproven"
	effectBudget   = "budget"
)

// BudgetDimensions are the accounted resources (Budget As Type).
var BudgetDimensions = []string{"calls", "wall_time_ms", "spend", "tokens", "deadline"}

var selectorRe = regexp.MustCompile(`^(\*|[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*(\.\*)?)$`)
var digitsRe = regexp.MustCompile(`^[0-9]+$`)

// LimitRuleError is a rule that cannot be parsed. Raised before any I/O.
type LimitRuleError struct{ msg string }

func (e *LimitRuleError) Error() string { return e.msg }

// Code is the stable SACT violation code.
func (e *LimitRuleError) Code() string { return "limit.unparseable" }

// LimitDecision is one authority decision, recorded on the Result.
type LimitDecision struct {
	Effect      string   `json:"effect"`
	Utility     string   `json:"utility"`
	Reason      string   `json:"reason"`
	LimitID     *string  `json:"limit_id"`
	Constraints []string `json:"constraints"`
}

func (d LimitDecision) model() map[string]any {
	var lid any
	if d.LimitID != nil {
		lid = *d.LimitID
	}
	cons := make([]any, len(d.Constraints))
	for i, c := range d.Constraints {
		cons[i] = c
	}
	return map[string]any{"effect": d.Effect, "utility": d.Utility, "reason": d.Reason, "limit_id": lid, "constraints": cons}
}

// ParseBudget returns (dimension, ceiling, true) for 'budget <dimension> <n>',
// ok=false for any other rule form, or an error for a malformed budget.
func ParseBudget(pattern string) (string, int64, bool, error) {
	parts := strings.Fields(pattern)
	if len(parts) == 0 || strings.ToLower(parts[0]) != "budget" {
		return "", 0, false, nil
	}
	valid := len(parts) == 3 && digitsRe.MatchString(parts[2])
	if valid {
		valid = false
		for _, dim := range BudgetDimensions {
			if parts[1] == dim {
				valid = true
			}
		}
	}
	if !valid {
		return "", 0, false, &LimitRuleError{fmt.Sprintf(
			"Invalid budget '%s': expected 'budget <%s> <non-negative integer>'", pattern, strings.Join(BudgetDimensions, "|"))}
	}
	n, err := strconv.ParseInt(parts[2], 10, 64)
	if err != nil {
		n = math.MaxInt64 // larger than any account can reach
	}
	return parts[1], n, true, nil
}

// Budgets returns every declared budget. A dimension declared twice is an
// error: two ceilings for one resource is ambiguity, not authority.
func Budgets(c *Contract) (map[string]int64, error) {
	out := map[string]int64{}
	for _, l := range c.Limits {
		dim, n, ok, err := ParseBudget(l.ActionPattern)
		if err != nil {
			return nil, err
		}
		if !ok {
			continue
		}
		if _, dup := out[dim]; dup {
			return nil, &budgetConflictError{fmt.Sprintf("budget '%s' is declared more than once", dim)}
		}
		out[dim] = n
	}
	return out, nil
}

type budgetConflictError struct{ msg string }

func (e *budgetConflictError) Error() string { return e.msg }

func hasASCIIPrefixFold(s, prefix string) bool {
	if len(s) < len(prefix) {
		return false
	}
	for i := 0; i < len(prefix); i++ {
		c := s[i]
		if 'A' <= c && c <= 'Z' {
			c += 'a' - 'A'
		}
		if c != prefix[i] {
			return false
		}
	}
	return true
}

// ParseRule returns (effect, selector). A budget rule returns the budget
// effect and an empty selector: it governs amounts, not capabilities.
func ParseRule(pattern string) (string, string, error) {
	_, _, isBudget, err := ParseBudget(pattern)
	if err != nil {
		return "", "", err
	}
	if isBudget {
		return effectBudget, "", nil
	}
	rule := strings.TrimSpace(pattern)
	for _, p := range []struct{ prefix, effect string }{
		{"deny ", EffectDeny}, {"allow ", EffectAllow}, {"require approval for ", EffectApproval}, {"unproven ", EffectUnproven},
	} {
		if hasASCIIPrefixFold(rule, p.prefix) {
			selector := strings.TrimSpace(rule[len(p.prefix):])
			if !selectorRe.MatchString(selector) {
				return "", "", &LimitRuleError{fmt.Sprintf("Invalid selector '%s' in limit rule '%s'", selector, pattern)}
			}
			return p.effect, selector, nil
		}
	}
	return "", "", &LimitRuleError{fmt.Sprintf("Unrecognised limit rule: '%s'", pattern)}
}

// Matches reports whether a selector governs a utility:
// '*', 'Ns.*' (prefix), an exact id, or a bare word naming the final id
// segment, the side-effect class or the utility type. Case-insensitive.
func Matches(selector string, u *Utility) bool {
	p := strings.TrimSpace(strings.ToLower(selector))
	uid := strings.ToLower(u.ID)
	switch {
	case p == "":
		return false
	case p == "*":
		return true
	case strings.HasSuffix(p, ".*"):
		prefix := strings.TrimRight(p[:len(p)-2], ".")
		return uid == prefix || strings.HasPrefix(uid, prefix+".")
	case p == uid:
		return true
	case !strings.Contains(p, "."):
		last := uid[strings.LastIndex(uid, ".")+1:]
		return last == p || p == u.SideEffects || p == u.Type
	}
	return false
}

// Evaluate decides one invocation: declaration order, last match wins.
// With no match, a read/none side effect is allowed and anything else,
// unknown included, is denied.
func Evaluate(c *Contract, u *Utility) LimitDecision {
	effect, reason := "", ""
	var limitID *string
	verbs := map[string]string{EffectDeny: "Denied", EffectAllow: "Allowed", EffectApproval: "Approval required", EffectUnproven: "UNPROVEN"}
	for i := range c.Limits {
		l := &c.Limits[i]
		eff, sel, err := ParseRule(l.ActionPattern)
		if err != nil || eff == effectBudget {
			continue // the validator refuses an unparseable rule before any run
		}
		if Matches(sel, u) {
			effect, limitID = eff, &l.ID
			reason = fmt.Sprintf("%s by limit '%s' (%s)", verbs[eff], l.ID, l.ActionPattern)
		}
	}
	if effect != "" {
		return LimitDecision{Effect: effect, Utility: u.ID, Reason: reason, LimitID: limitID, Constraints: []string{}}
	}
	if u.SideEffects == "none" || u.SideEffects == "read" {
		return LimitDecision{Effect: EffectAllow, Utility: u.ID, Reason: "No limit matched; safe read-only capability permitted by default", Constraints: []string{}}
	}
	return LimitDecision{Effect: EffectDeny, Utility: u.ID,
		Reason: fmt.Sprintf("No limit matched; mutation/unknown effect '%s' denied by default", u.SideEffects), Constraints: []string{}}
}
