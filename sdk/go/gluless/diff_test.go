package gluless

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func diffFixture(limits string, utils string) string {
	return `{"id":"d","goals":[{"id":"g","expression":"services.api.status == healthy"}],"limits":[` + limits + `],"utilities":[` + utils + `]}`
}

const uRead = `{"id":"Svc.read","name":"read","namespace":"Svc","description":"","type":"read","side_effects":"read","transport":{"type":"openapi","method":"GET","path":"/s"}}`
const uRestart = `{"id":"Svc.restart","name":"restart","namespace":"Svc","description":"","type":"mutation","side_effects":"update","transport":{"type":"openapi","method":"POST","path":"/s/restart"}}`
const uDelete = `{"id":"Svc.delete","name":"delete","namespace":"Svc","description":"","type":"mutation","side_effects":"delete","transport":{"type":"openapi","method":"DELETE","path":"/s"}}`

func TestDiffWideningAndNarrowing(t *testing.T) {
	before, v := DecodeContract([]byte(diffFixture(`{"id":"l0","action_pattern":"deny *"},{"id":"l1","action_pattern":"allow read"},{"id":"l2","action_pattern":"budget calls 5"}`, uRead+","+uRestart+","+uDelete)))
	if len(v) > 0 {
		t.Fatal(v)
	}
	after, v := DecodeContract([]byte(diffFixture(`{"id":"l0","action_pattern":"deny *"},{"id":"l1","action_pattern":"allow read"},{"id":"l3","action_pattern":"allow Svc.delete"},{"id":"l4","action_pattern":"require approval for Svc.restart"},{"id":"l2","action_pattern":"budget calls 9"}`, uRead+","+uRestart+","+uDelete)))
	if len(v) > 0 {
		t.Fatal(v)
	}
	d := Diff(before, after)
	if len(d.Widening()) != 2 || !d.Changed() {
		t.Fatalf("expected 2 widening changes: %v", d.Lines())
	}
	lines := d.Lines()
	if lines[5] != "WIDENING=2" || !strings.HasPrefix(lines[6], "WIDENS CHANGED  Svc.delete") || !strings.Contains(lines[6], "decision deny->allow") {
		t.Fatalf("lines: %v", lines)
	}
	if !strings.Contains(strings.Join(lines, "\n"), "BUDGET   calls 5->9") {
		t.Fatalf("budget line missing: %v", lines)
	}
	if back := Diff(after, before); len(back.Widening()) != 0 || !back.Changed() {
		t.Fatalf("reverse must narrow only: %v", back.Lines())
	}
	same := Diff(before, before)
	if same.Changed() || same.Lines()[4] != "CHANGED=NO" {
		t.Fatal("identical contracts changed")
	}
}

// Cross-runtime: the Python reference renders the same record bytes.
func TestDiffMatchesPythonRenderer(t *testing.T) {
	py := filepath.Join("..", "python", ".venv", "bin", "python")
	if _, err := os.Stat(py); err != nil {
		t.Skip("python venv not present")
	}
	dir := t.TempDir()
	b := diffFixture(`{"id":"l0","action_pattern":"deny *"},{"id":"l1","action_pattern":"allow read"},{"id":"l2","action_pattern":"budget calls 5"}`, uRead+","+uRestart)
	a := diffFixture(`{"id":"l0","action_pattern":"deny *"},{"id":"l1","action_pattern":"allow read"},{"id":"l3","action_pattern":"allow Svc.delete"},{"id":"l2","action_pattern":"budget spend 3"}`, uRead+","+uDelete)
	bp, ap := filepath.Join(dir, "b.json"), filepath.Join(dir, "a.json")
	os.WriteFile(bp, []byte(b), 0o644)
	os.WriteFile(ap, []byte(a), 0o644)
	cmd := exec.Command(py, "-m", "gluless", "diff", "--before", bp, "--after", ap)
	cmd.Dir = filepath.Join("..", "python")
	out, err := cmd.CombinedOutput()
	if err != nil {
		if strings.Contains(string(out), "No module named gluless") {
			t.Skip("python gluless not importable")
		}
		t.Fatalf("python diff failed: %v\n%s", err, out)
	}
	bc, _ := DecodeContract([]byte(b))
	ac, _ := DecodeContract([]byte(a))
	got := strings.Join(Diff(bc, ac).Lines(), "\n") + "\n"
	if got != string(out) {
		t.Fatalf("diff differs\n--- python ---\n%s\n--- go ---\n%s", out, got)
	}
}
