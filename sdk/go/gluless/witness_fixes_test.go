package gluless

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
)

// Numbers compare as the reference runtime holds them after json.loads:
// integer literals exactly, never rounded through float64.
func TestPyCompareIsExact(t *testing.T) {
	cases := []struct {
		state, goal string
		want        bool
	}{
		{`{"n": 9007199254740993}`, "n == 9007199254740992", false},
		{`{"n": 9007199254740993}`, "n > 9007199254740992", true},
		{`{"n": 9007199254740993}`, "n != 9007199254740992", true},
		{`{"n": 9007199254740992.0}`, "n == 9007199254740993", false},
		{`{"n": 9007199254740992.0}`, "n == 9007199254740992", true},
		{`{"n": 1.0}`, "n == 1", true},
		{`{"n": 123456789012345678901234567890}`, "n > 123456789012345678901234567889", true},
		{`{"n": 1e400}`, "n > 123456789012345678901234567890", true},
		{`{"n": -1e400}`, "n < -123456789012345678901234567890", true},
		{`{"n": 0.1}`, "n == 0.1", true},
		{`{"n": true}`, "n == 1", false},
	}
	for _, c := range cases {
		state, err := decodeJSON([]byte(c.state))
		if err != nil {
			t.Fatal(err)
		}
		got, err := EvaluateGoal(c.goal, state)
		if err != nil {
			t.Fatalf("%s: %v", c.goal, err)
		}
		if got != c.want {
			t.Errorf("%s on %s = %v, want %v", c.goal, c.state, got, c.want)
		}
	}
}

// A counter above 2^53 survives a snapshot round-trip unchanged.
func TestBudgetRestoreKeepsIntegersExact(t *testing.T) {
	b := &budgetAccount{}
	state, err := decodeJSON([]byte(`{"calls": 9007199254740993, "spend": 9007199254740993, "elapsed_ms": 9007199254740993}`))
	if err != nil {
		t.Fatal(err)
	}
	b.restore(state.(map[string]any))
	if b.calls != 9007199254740993 || b.spend != 9007199254740993 || b.elapsedMs != 9007199254740993 {
		t.Fatalf("restored %d %d %d", b.calls, b.spend, b.elapsedMs)
	}
}

// Stored counters read as the reference runtime's int() reads them.
func TestToInt64MatchesPythonInt(t *testing.T) {
	cases := map[string]int64{`1.5`: 1, `-1.5`: -1, `"7"`: 7, `true`: 1, `9007199254740993`: 9007199254740993,
		`1e30`: math.MaxInt64, `99999999999999999999`: math.MaxInt64}
	for in, want := range cases {
		v, err := decodeJSON([]byte(in))
		if err != nil {
			t.Fatal(err)
		}
		if got, ok := toInt64(v); !ok || got != want {
			t.Errorf("toInt64(%s) = %d, %v; want %d", in, got, ok, want)
		}
	}
}

// CPython's json.loads refuses integer literals over 4300 digits; so does Go.
func TestIntegerDigitLimit(t *testing.T) {
	if _, err := decodeJSON([]byte(strings.Repeat("9", 4300))); err != nil {
		t.Fatal(err)
	}
	if _, err := decodeJSON([]byte(`{"n": ` + strings.Repeat("9", 4301) + `}`)); err == nil {
		t.Fatal("4301-digit integer decoded")
	}
	if _, err := ParseGoal("n == " + strings.Repeat("9", 4301)); err == nil {
		t.Fatal("4301-digit goal literal parsed")
	}
}

// A spend that would pass int64 is compared exactly, never wrapped or saturated.
func TestSpendCheckIsExact(t *testing.T) {
	cost := int64(1) << 62
	b := &budgetAccount{ceilings: map[string]int64{"spend": math.MaxInt64}, spend: 3 * (cost / 2) * 1}
	if err := b.check(&Utility{ID: "U", Cost: &cost}); err == nil {
		t.Fatal("spend 2^62*1.5 + 2^62 passed a MaxInt64 ceiling")
	}
	b.spend = math.MinInt64 + 5
	small := int64(1)
	if err := b.check(&Utility{ID: "U", Cost: &small}); err != nil {
		t.Fatalf("negative restored spend refused a call Python allows: %v", err)
	}
}

func TestAddSatNeverWraps(t *testing.T) {
	if got := addSat(math.MaxInt64-1, 5); got != math.MaxInt64 {
		t.Fatalf("addSat = %d", got)
	}
	if got := addSat(-1, 1); got != 0 {
		t.Fatalf("addSat(-1, 1) = %d", got)
	}
	if got := addSat(math.MinInt64+5, 1); got != math.MinInt64+6 {
		t.Fatalf("addSat(min+5, 1) = %d", got)
	}
	if got := addSat(2, 3); got != 5 {
		t.Fatalf("addSat = %d", got)
	}
}

// Version gate: a run recorded before evidence format 2 is refused before any
// I/O and stays waiting; it is never resumed into a mixed record.
func TestResumeRefusesUnversionedEvidence(t *testing.T) {
	c := loadCase(t, filepath.Join("..", "..", "..", "conformance", "v0.1", "dact", "approval-stops-before-call.json"))
	contract, violations := ContractFromValue(c["contract"])
	if violations != nil {
		t.Fatal(violations)
	}
	srv := &scriptedServer{world: deepCopy(c["world"]).(map[string]any), routes: c["routes"].(map[string]any)}
	ts := httptest.NewServer(srv)
	defer ts.Close()
	store := NewMemoryRunStore()
	opt := Options{ServerURL: ts.URL, Store: store}
	result := NewRuntime(contract, "r1").Execute(map[string]any{}, opt)
	if result.Status != "waiting_for_approval" {
		t.Fatalf("status %s", result.Status)
	}
	state, _ := store.Load("r1")
	for _, e := range asMaps(state["evidence"]) {
		delete(e["provenance"].(map[string]any), "evidence_format")
	}
	if err := store.Save("r1", state); err != nil {
		t.Fatal(err)
	}
	before := len(srv.log())
	_, err := NewRuntime(contract, "r1").Resume(approvalFor(result.PendingApproval, map[string]any{"decision": "approved"}), opt)
	var unbound *ApprovalBindingError
	if !errors.As(err, &unbound) || !strings.Contains(err.Error(), "evidence format") {
		t.Fatalf("err = %v", err)
	}
	if len(srv.log()) != before {
		t.Fatalf("calls after refusal: %v", srv.log())
	}
	if after, _ := store.Load("r1"); strOf(after["status"]) != "waiting_for_approval" {
		t.Fatalf("status %v", after["status"])
	}
}

func TestEvidenceCarriesFormat(t *testing.T) {
	ev := buildEvidence("state_observation", map[string]any{}, "U", "r", "c", "c@x", "", nil)
	if ev.Provenance["evidence_format"] != EvidenceFormat {
		t.Fatalf("provenance %v", ev.Provenance)
	}
}

func mustPanic(t *testing.T, want string, f func()) {
	t.Helper()
	defer func() {
		r := recover()
		if r == nil || !strings.Contains(fmt.Sprint(r), want) {
			t.Fatalf("panic %v, want %q", r, want)
		}
	}()
	f()
}

// Same refusal as the reference runtime: no prefix, wrong length or case is not trimmed.
func TestEvidenceIDRefusesUnprefixedDigests(t *testing.T) {
	for _, d := range []string{strings.Repeat("0", 64), "sha256:" + strings.Repeat("A", 64), "sha256:" + strings.Repeat("0", 63), "md5:" + strings.Repeat("0", 64)} {
		mustPanic(t, "not a sha256 digest", func() { evidenceID(d) })
	}
	if got := evidenceID("sha256:" + strings.Repeat("ab", 32)); got != "evidence:"+strings.Repeat("ab", 8) {
		t.Fatal(got)
	}
}

func TestInvocationCannotOverwriteTheSource(t *testing.T) {
	for _, k := range []string{"utility", "server", "kind"} {
		mustPanic(t, "reserved or unknown", func() {
			buildEvidence("state_observation", map[string]any{}, "U", "r", "c", "c@x", "", map[string]any{"step": 0, k: "x"})
		})
	}
}

// Resume refuses, before any I/O, a snapshot whose evidence is not a list or
// whose counters are not integers; the run stays waiting.
func TestResumeRefusesMalformedSnapshots(t *testing.T) {
	edits := map[string]func(map[string]any){
		"evidence string": func(s map[string]any) { s["evidence"] = "x" },
		"evidence object": func(s map[string]any) { s["evidence"] = map[string]any{"a": 1} },
		"evidence null":   func(s map[string]any) { s["evidence"] = nil },
		"evidence number": func(s map[string]any) { s["evidence"] = json.Number("5") },
		"evidence item":   func(s map[string]any) { s["evidence"] = append(s["evidence"].([]any), "x") },
		"step float":      func(s map[string]any) { s["step"] = json.Number("1.5") },
		"step string":     func(s map[string]any) { s["step"] = "1" },
		"spend null":      func(s map[string]any) { s["budget"] = map[string]any{"spend": nil} },
		"calls bool":      func(s map[string]any) { s["budget"] = map[string]any{"calls": true} },
		"budget string":   func(s map[string]any) { s["budget"] = "x" },
	}
	for name, edit := range edits {
		t.Run(name, func(t *testing.T) {
			c := loadCase(t, filepath.Join("..", "..", "..", "conformance", "v0.1", "dact", "approval-stops-before-call.json"))
			contract, _ := ContractFromValue(c["contract"])
			srv := &scriptedServer{world: deepCopy(c["world"]).(map[string]any), routes: c["routes"].(map[string]any)}
			ts := httptest.NewServer(srv)
			defer ts.Close()
			store := NewMemoryRunStore()
			opt := Options{ServerURL: ts.URL, Store: store}
			result := NewRuntime(contract, "r1").Execute(map[string]any{}, opt)
			state, _ := store.Load("r1")
			edit(state)
			if err := store.Save("r1", state); err != nil {
				t.Fatal(err)
			}
			before := len(srv.log())
			_, err := NewRuntime(contract, "r1").Resume(approvalFor(result.PendingApproval, map[string]any{"decision": "approved"}), opt)
			var unbound *ApprovalBindingError
			if !errors.As(err, &unbound) {
				t.Fatalf("err = %v", err)
			}
			if len(srv.log()) != before {
				t.Fatalf("I/O after refusal: %v", srv.log())
			}
			if after, _ := store.Load("r1"); strOf(after["status"]) != "waiting_for_approval" {
				t.Fatalf("status %v", after["status"])
			}
		})
	}
}

// Budget ceilings: ASCII digits only; any length, larger than int64 counts as its max.
func TestBudgetCeilingParsing(t *testing.T) {
	if _, n, ok, err := ParseBudget("budget spend " + strings.Repeat("9", 5000)); err != nil || !ok || n != math.MaxInt64 {
		t.Fatalf("long ceiling: %d %v %v", n, ok, err)
	}
	if _, _, _, err := ParseBudget("budget spend ١٢"); err == nil {
		t.Fatal("non-ASCII digits accepted")
	}
}

// The LEDGER detail says whether verification was pinned; unpinned is weaker.
func TestLedgerDetailNamesThePin(t *testing.T) {
	c := loadCase(t, filepath.Join("..", "..", "..", "conformance", "v0.1", "verify", "satisfied-run-verifies.json"))
	contract, vs := ContractFromValue(c["contract"])
	if vs != nil {
		t.Fatal(vs)
	}
	record := c["record"].(map[string]any)
	detail := func(head string) string {
		for _, ch := range VerifyHead(contract, record, head).Checks {
			if ch.Name == "LEDGER" {
				return ch.Detail
			}
		}
		return ""
	}
	if d := detail(""); !strings.Contains(d, "unpinned") || !strings.Contains(d, "--head") {
		t.Fatalf("unpinned detail %q", d)
	}
	if d := detail(strOf(record["ledger_head"])); !strings.HasSuffix(d, "(pinned)") {
		t.Fatalf("pinned detail %q", d)
	}
}
