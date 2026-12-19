package gluless

import (
	"fmt"
	"math"
	"math/big"
	"time"
)

// BudgetExceededError is an invocation that would exceed a declared budget.
// Raised before I/O.
type BudgetExceededError struct{ msg string }

func (e *BudgetExceededError) Error() string { return e.msg }

// budgetAccount accounts calls, spend and active wall time. Checked before
// every invocation, observations included; charged when a call is attempted.
type budgetAccount struct {
	ceilings  map[string]int64
	clock     func() time.Time
	calls     int64
	spend     int64
	elapsedMs int64
	started   *time.Time
}

func newBudgetAccount(c *Contract, clock func() time.Time) (*budgetAccount, error) {
	ceilings, err := Budgets(c)
	if err != nil {
		return nil, err
	}
	return &budgetAccount{ceilings: ceilings, clock: clock}, nil
}

func (b *budgetAccount) start() {
	now := b.clock()
	b.started = &now
}

func (b *budgetAccount) nowMs() int64 {
	if b.started == nil {
		return b.elapsedMs
	}
	return b.elapsedMs + int64(math.Round(float64(b.clock().Sub(*b.started))/float64(time.Millisecond)))
}

// pause folds active time into elapsed so it persists; approval waits are not charged.
func (b *budgetAccount) pause() {
	b.elapsedMs = b.nowMs()
	b.started = nil
}

func (b *budgetAccount) remaining() (time.Duration, bool) {
	ceiling, ok := b.ceilings["wall_time_ms"]
	if !ok {
		return 0, false
	}
	ms := ceiling - b.nowMs()
	if ms < 0 {
		ms = 0
	}
	return time.Duration(ms) * time.Millisecond, true
}

func (b *budgetAccount) check(u *Utility) error {
	if c, ok := b.ceilings["calls"]; ok && b.calls+1 > c {
		return &BudgetExceededError{fmt.Sprintf("Budget exhausted: calls %d/%d; %s not invoked", b.calls, c, u.ID)}
	}
	if c, ok := b.ceilings["wall_time_ms"]; ok && b.nowMs() >= c {
		return &BudgetExceededError{fmt.Sprintf("Budget exhausted: wall_time_ms %d/%d; %s not invoked", b.nowMs(), c, u.ID)}
	}
	if c, ok := b.ceilings["spend"]; ok {
		if u.Cost == nil {
			return &BudgetExceededError{fmt.Sprintf("%s declares no cost; refused under a spend budget", u.ID)}
		}
		// Exact: spend+cost > c in unbounded integers, as the reference runtime
		// computes it, whatever a restored (possibly edited) spend holds.
		if sum := new(big.Int).Add(big.NewInt(b.spend), big.NewInt(*u.Cost)); sum.Cmp(big.NewInt(c)) > 0 {
			return &BudgetExceededError{fmt.Sprintf("Budget exhausted: spend %d+%d > %d; %s not invoked", b.spend, *u.Cost, c, u.ID)}
		}
	}
	return nil
}

func (b *budgetAccount) charge(u *Utility) {
	b.calls++
	if u.Cost != nil {
		b.spend = addSat(b.spend, *u.Cost)
	}
}

// BudgetUse is a declared budget and what the run used.
type BudgetUse struct {
	Limit int64 `json:"limit"`
	Used  int64 `json:"used"`
}

func (b *budgetAccount) report() map[string]BudgetUse {
	used := map[string]int64{"calls": b.calls, "spend": b.spend, "wall_time_ms": b.nowMs()}
	out := map[string]BudgetUse{}
	for dim, ceiling := range b.ceilings {
		out[dim] = BudgetUse{Limit: ceiling, Used: used[dim]}
	}
	return out
}

func (b *budgetAccount) state() map[string]any {
	return map[string]any{"calls": b.calls, "spend": b.spend, "elapsed_ms": b.nowMs()}
}

func (b *budgetAccount) restore(state map[string]any) {
	get := func(k string) int64 {
		n, _ := toInt64(state[k])
		return n
	}
	b.calls, b.spend, b.elapsedMs = get("calls"), get("spend"), get("elapsed_ms")
}
