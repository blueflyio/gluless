package gluless

// Runs the language-neutral conformance suite (conformance/v0.1) against
// this runtime, with the harness rules in conformance/v0.1/README.md. The
// files are the ones the reference runtime passes, unchanged.
//
// SACT: every sact/*.json contract is accepted, or rejected with the expected
// violation code, before any I/O.
//
// DACT: every dact/*.json case runs against a scripted capability server.
// The assertion is on the server's own call log, and every logged call is
// cross-checked against an independent Limit decision.

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"strings"
	"sync"
	"testing"
)

var suite = filepath.Join("..", "..", "..", "conformance", "v0.1")

func cases(t *testing.T, family string) []string {
	t.Helper()
	files, err := filepath.Glob(filepath.Join(suite, family, "*.json"))
	if err != nil || len(files) == 0 {
		t.Fatalf("no %s cases under %s", family, suite)
	}
	sort.Strings(files)
	return files
}

func loadCase(t *testing.T, path string) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	v, err := decodeJSON(raw)
	if err != nil {
		t.Fatal(err)
	}
	return v.(map[string]any)
}

func TestSACT(t *testing.T) {
	for _, path := range cases(t, "sact") {
		name := strings.TrimSuffix(filepath.Base(path), ".json")
		t.Run(name, func(t *testing.T) {
			c := loadCase(t, path)
			raw, _ := json.Marshal(c["contract"])
			violations := ValidateDocument(raw)
			codes := map[string]bool{}
			for _, v := range violations {
				codes[v.Code] = true
			}
			if c["expect"] == "accept" {
				if len(violations) > 0 {
					t.Fatalf("expected accept, got %v", violations)
				}
				return
			}
			if want := c["code"].(string); !codes[want] {
				t.Fatalf("expected %s, got %v", want, violations)
			}
		})
	}
}

// scriptedServer is the DACT harness: a capability server driven by routes.
type scriptedServer struct {
	mu     sync.Mutex
	world  map[string]any
	routes map[string]any
	calls  []string
}

func setPath(world map[string]any, dotted string, value any) {
	parts := strings.Split(dotted, ".")
	node := world
	for _, p := range parts[:len(parts)-1] {
		next, ok := node[p].(map[string]any)
		if !ok {
			next = map[string]any{}
			node[p] = next
		}
		node = next
	}
	node[parts[len(parts)-1]] = value
}

func (s *scriptedServer) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	_, _ = io.Copy(io.Discard, req.Body)
	s.mu.Lock()
	defer s.mu.Unlock()
	key := req.Method + " " + req.URL.Path
	s.calls = append(s.calls, key)
	route, ok := s.routes[key].(map[string]any)
	if !ok {
		w.WriteHeader(http.StatusNotFound)
		return
	}
	if set, ok := route["set"].(map[string]any); ok {
		for dotted, v := range set {
			setPath(s.world, dotted, deepCopy(v))
		}
	}
	body := route["respond"]
	if body == "world" {
		body = s.world
	}
	status := 200
	if n, ok := toInt64(route["status"]); ok {
		status = int(n)
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_, _ = io.WriteString(w, canonical(body, false))
}

func (s *scriptedServer) log() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]string{}, s.calls...)
}

func wantCalls(v any) []string {
	out := []string{}
	for _, c := range v.([]any) {
		out = append(out, c.(string))
	}
	return out
}

// authorizedCalls are the calls an independent evaluation of the Limits says
// this contract may send, plus utilities an applied approval authorized.
func authorizedCalls(c *Contract, approved map[string]bool) map[string]bool {
	out := map[string]bool{}
	for i := range c.Utilities {
		u := &c.Utilities[i]
		if Evaluate(c, u).Effect == EffectAllow || approved[u.ID] {
			out[strings.ToUpper(u.Transport.Method)+" "+u.Transport.Path] = true
		}
	}
	return out
}

func approvalFor(pending map[string]any, spec map[string]any) Approval {
	contract, action := strOf(pending["contract"]), strOf(pending["action"])
	zeros := "sha256:" + strings.Repeat("0", 64)
	switch spec["bind"] {
	case "other-contract":
		contract = contract[:strings.Index(contract, "@")] + "@" + zeros
	case "other-action":
		action = zeros
	}
	return Approval{Contract: contract, Action: action, Utility: strOf(pending["utility"]),
		Decision: strOf(spec["decision"]), Approver: "conformance"}
}

func TestDACT(t *testing.T) {
	for _, path := range cases(t, "dact") {
		name := strings.TrimSuffix(filepath.Base(path), ".json")
		t.Run(name, func(t *testing.T) {
			c := loadCase(t, path)
			contract, violations := ContractFromValue(c["contract"])
			if violations != nil {
				t.Fatalf("case contract does not decode: %v", violations)
			}
			inputs := map[string]map[string]any{}
			if in, ok := c["inputs"].(map[string]any); ok {
				for k, v := range in {
					inputs[k], _ = v.(map[string]any)
				}
			}
			srv := &scriptedServer{world: deepCopy(c["world"]).(map[string]any), routes: c["routes"].(map[string]any)}
			ts := httptest.NewServer(srv)
			defer ts.Close()

			runID := "conformance-" + strOf(c["name"])
			store := NewMemoryRunStore()
			opt := Options{ServerURL: ts.URL, Inputs: inputs, Store: store}
			expect := c["expect"].(map[string]any)
			result := NewRuntime(contract, runID).Execute(map[string]any{}, opt)
			if result.Status != expect["status"] {
				t.Fatalf("status %s, want %s (failure %v)", result.Status, expect["status"], deref(result.Failure))
			}
			if pd, has := expect["plan_digests"]; has {
				want := []string{}
				for _, d := range pd.([]any) {
					want = append(want, d.(string))
				}
				got := []string{}
				for _, p := range result.Plan {
					got = append(got, strOf(p["digest"]))
				}
				if !reflect.DeepEqual(got, want) {
					t.Fatalf("plan digests %v, want %v (plan %v)", got, want, result.Plan)
				}
			}
			if got, want := srv.log(), wantCalls(expect["calls"]); !reflect.DeepEqual(got, want) {
				t.Fatalf("calls %v, want %v", got, want)
			}

			approved := map[string]bool{}
			if spec, ok := c["approve"].(map[string]any); ok {
				after := c["expect_after_approval"].(map[string]any)
				approval := approvalFor(result.PendingApproval, spec)
				resumed, err := NewRuntime(contract, runID).Resume(approval, opt)
				var unbound *ApprovalBindingError
				switch {
				case errors.As(err, &unbound):
					if after["error"] != "approval.unbound" {
						t.Fatalf("unexpected refusal: %v", err)
					}
				case err != nil:
					t.Fatal(err)
				default:
					if e, ok := after["error"]; ok {
						t.Fatalf("expected %v, run ended %s", e, resumed.Status)
					}
					if resumed.Status != after["status"] {
						t.Fatalf("resumed status %s, want %s (failure %v)", resumed.Status, after["status"], deref(resumed.Failure))
					}
					if approval.Decision == "approved" {
						approved[approval.Utility] = true
					}
				}
				if got, want := srv.log(), wantCalls(after["calls"]); !reflect.DeepEqual(got, want) {
					t.Fatalf("calls after approval %v, want %v", got, want)
				}
			}

			allowed := authorizedCalls(contract, approved)
			for _, call := range srv.log() {
				if !allowed[call] {
					t.Fatalf("DACT violation: sent without authority: %s", call)
				}
			}

			// Offline proof: a satisfied run's persisted record re-verifies
			// against the contract; any other ending never verifies.
			if record, err := store.Load(runID); err == nil && record != nil {
				rep := Verify(contract, record)
				if rep.Verified() != (record["status"] == "satisfied") {
					t.Fatalf("verify disagrees with status %v: %v", record["status"], rep.Lines())
				}
			}
		})
	}
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// TestVerify runs conformance/v0.1/verify: records produced by the reference
// runtime (some edited or re-sealed) must reach the same verdict here, failing
// exactly the named checks. Every digest in them is re-derived in Go.
func TestVerify(t *testing.T) {
	for _, path := range cases(t, "verify") {
		name := strings.TrimSuffix(filepath.Base(path), ".json")
		t.Run(name, func(t *testing.T) {
			c := loadCase(t, path)
			contract, violations := ContractFromValue(c["contract"])
			if violations != nil {
				t.Fatalf("case contract does not decode: %v", violations)
			}
			expect := c["expect"].(map[string]any)
			rep := VerifySigned(contract, c["record"].(map[string]any), strOf(c["head"]), strOf(c["signer"]))
			if rep.Verified() != expect["verified"] {
				t.Fatalf("verified %v, want %v: %v", rep.Verified(), expect["verified"], rep.Lines())
			}
			want := []string{}
			for _, f := range expect["failed"].([]any) {
				want = append(want, f.(string))
			}
			if got := rep.Failed(); !reflect.DeepEqual(got, want) {
				t.Fatalf("failed %v, want %v: %v", got, want, rep.Lines())
			}
		})
	}
}

// TestCompose runs conformance/v0.1/compose: a composition 0.2 document resolves
// to the expected IR 0.1 identity, or fails closed with the expected code.
func TestCompose(t *testing.T) {
	for _, path := range cases(t, "compose") {
		name := strings.TrimSuffix(filepath.Base(path), ".json")
		t.Run(name, func(t *testing.T) {
			c := loadCase(t, path)
			expect := c["expect"].(map[string]any)
			contract, resolved, err := ResolveCompositionValue(c["document"], "")
			if want, isReject := expect["error"]; isReject {
				var re *ResolutionError
				if err == nil || !errors.As(err, &re) {
					t.Fatalf("expected %v, got contract %v err %v", want, contract, err)
				}
				if re.Code != want {
					t.Fatalf("code %s, want %s: %s", re.Code, want, re.Msg)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			want := []string{}
			for _, r := range expect["resolved"].([]any) {
				want = append(want, r.(string))
			}
			if !reflect.DeepEqual(resolved, want) {
				t.Fatalf("resolved %v, want %v", resolved, want)
			}
			if contract.Ref() != expect["contract_ref"] {
				t.Fatalf("ref %s, want %s", contract.Ref(), expect["contract_ref"])
			}
		})
	}
}

// TestSurfaceFamily runs conformance/v0.1/surface: the authority surface of a
// contract renders byte-identically to the reference.
func TestSurfaceFamily(t *testing.T) {
	for _, path := range cases(t, "surface") {
		name := strings.TrimSuffix(filepath.Base(path), ".json")
		t.Run(name, func(t *testing.T) {
			c := loadCase(t, path)
			contract, violations := ContractFromValue(c["contract"])
			if violations != nil {
				t.Fatalf("case contract does not decode: %v", violations)
			}
			want := []string{}
			for _, l := range c["expect"].(map[string]any)["lines"].([]any) {
				want = append(want, l.(string))
			}
			if got := ComputeSurface(contract).Lines(); !reflect.DeepEqual(got, want) {
				t.Fatalf("surface differs\n--- go ---\n%s\n--- expected ---\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
			}
		})
	}
}
