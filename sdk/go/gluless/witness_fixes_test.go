package gluless

import (
	"errors"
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

func TestAddSatNeverWraps(t *testing.T) {
	if got := addSat(math.MaxInt64-1, 5); got != math.MaxInt64 {
		t.Fatalf("addSat = %d", got)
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
