package gluless

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

const composeFixtureContract = `{"id":"c","goals":[{"id":"healthy","expression":"services.api.status == healthy"}],
"limits":[{"id":"deny-all","action_pattern":"deny *"},{"id":"allow-list","action_pattern":"allow Svc.services.list"}],
"utilities":[{"id":"Svc.services.list","name":"services.list","namespace":"Svc","description":"","type":"read","side_effects":"read",
"transport":{"type":"openapi","method":"GET","path":"/services"}}]}`

func composeFixture(t *testing.T) (store string, doc string, want *Contract) {
	t.Helper()
	inline, v := DecodeContract([]byte(composeFixtureContract))
	if len(v) > 0 {
		t.Fatalf("fixture invalid: %v", v)
	}
	store = t.TempDir()
	m := inline.Model()
	gRef, _, err := PublishNode("goal", "deployment.healthy", m["goals"].([]any)[0].(map[string]any), store)
	if err != nil {
		t.Fatal(err)
	}
	l0Ref, _, _ := PublishNode("limit", "org.deny-all", m["limits"].([]any)[0].(map[string]any), store)
	l1Ref, _, _ := PublishNode("limit", "org.allow-list", m["limits"].([]any)[1].(map[string]any), store)
	uRef, _, _ := PublishNode("utility", "svc.list", m["utilities"].([]any)[0].(map[string]any), store)
	doc = `{"composition_version":"0.2.0","id":"c",
"goals":[{"ref":"` + gRef + `"}],
"limits":[{"ref":"` + l0Ref + `"},{"ref":"` + l1Ref + `"}],
"utilities":[{"ref":"` + uRef + `"}]}`
	return store, doc, inline
}

func TestResolveFromStoreMatchesInlineDigest(t *testing.T) {
	store, doc, want := composeFixture(t)
	got, resolved, err := ResolveComposition([]byte(doc), store)
	if err != nil {
		t.Fatal(err)
	}
	if len(resolved) != 4 || !strings.HasPrefix(resolved[0], "goal://") || !strings.HasPrefix(resolved[3], "utility://") {
		t.Fatalf("resolved order wrong: %v", resolved)
	}
	if got.Ref() != want.Ref() {
		t.Fatalf("resolved contract ref %s != inline %s", got.Ref(), want.Ref())
	}
}

func TestResolveFailsClosed(t *testing.T) {
	store, doc, _ := composeFixture(t)
	// tamper one stored node
	entries, _ := os.ReadDir(store)
	for _, e := range entries {
		p := filepath.Join(store, e.Name())
		b, _ := os.ReadFile(p)
		if strings.Contains(string(b), "deny *") {
			os.WriteFile(p, []byte(strings.Replace(string(b), "deny *", "allow *", 1)), 0o644)
		}
	}
	if _, _, err := ResolveComposition([]byte(doc), store); err == nil || !strings.Contains(err.Error(), "does not match") {
		t.Fatalf("tampered content must fail: %v", err)
	}
	// kind mismatch
	bad := strings.Replace(doc, `"goals":[{"ref":"goal://`, `"goals":[{"ref":"limit://`, 1)
	if _, _, err := ResolveComposition([]byte(bad), store); err == nil {
		t.Fatal("kind mismatch must fail")
	}
	// missing
	missing := `{"id":"c","goals":[],"limits":[{"ref":"limit://nope@sha256:` + strings.Repeat("0", 64) + `"}],"utilities":[]}`
	if _, _, err := ResolveComposition([]byte(missing), store); err == nil || !strings.Contains(err.Error(), "not found") {
		t.Fatalf("missing must fail: %v", err)
	}
	// malformed ref and unknown key
	if _, _, err := ResolveComposition([]byte(`{"id":"c","goals":[{"ref":"goal://x@sha1:abc"}],"limits":[],"utilities":[]}`), ""); err == nil {
		t.Fatal("malformed ref must fail")
	}
	if _, _, err := ResolveComposition([]byte(`{"id":"c","goals":[],"limits":[],"utilities":[],"extra":1}`), ""); err == nil {
		t.Fatal("unknown key must fail")
	}
}

// Cross-runtime: the Python reference resolves the same document to the same contract ref.
func TestResolveMatchesPythonReference(t *testing.T) {
	py := filepath.Join("..", "python", ".venv", "bin", "python")
	if _, err := os.Stat(py); err != nil {
		t.Skip("python venv not present")
	}
	store, doc, _ := composeFixture(t)
	docPath := filepath.Join(t.TempDir(), "doc.json")
	os.WriteFile(docPath, []byte(doc), 0o644)
	cmd := exec.Command(py, "-m", "gluless", "resolve", "--document", docPath, "--refs", store)
	cmd.Dir = filepath.Join("..", "python")
	out, err := cmd.CombinedOutput()
	if err != nil {
		if strings.Contains(string(out), "No module named gluless") {
			t.Skip("python gluless not importable")
		}
		t.Fatalf("python resolve failed: %v\n%s", err, out)
	}
	var pyRef string
	for _, line := range strings.Split(string(out), "\n") {
		if strings.HasPrefix(line, "CONTRACT_REF=") {
			pyRef = strings.TrimPrefix(line, "CONTRACT_REF=")
		}
	}
	got, _, err := ResolveComposition([]byte(doc), store)
	if err != nil {
		t.Fatal(err)
	}
	if pyRef == "" || got.Ref() != pyRef {
		t.Fatalf("go %s != python %s\n%s", got.Ref(), pyRef, out)
	}
}
