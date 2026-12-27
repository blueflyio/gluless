package gluless

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// The Python renderer is the reference; the Go report must match it byte for byte
// on the SACT accept fixtures. Skips when no Python runtime with gluless is available.
func TestSurfaceMatchesPythonRenderer(t *testing.T) {
	root, _ := filepath.Abs(filepath.Join("..", "..", ".."))
	py := filepath.Join(root, "sdk", "python", ".venv", "bin", "python")
	if _, err := os.Stat(py); err != nil {
		py = "python3"
	}
	if out, err := exec.Command(py, "-c", "import gluless.surface").CombinedOutput(); err != nil {
		t.Skipf("python gluless not importable: %s", strings.TrimSpace(string(out)))
	}
	fixtures, _ := filepath.Glob(filepath.Join(root, "conformance", "v0.1", "sact", "accept-*.json"))
	if len(fixtures) == 0 {
		t.Fatal("no SACT accept fixtures")
	}
	for _, f := range fixtures {
		data, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		c, viol := DecodeContract(extractContract(t, data))
		if c == nil {
			t.Fatalf("%s: %v", f, viol)
		}
		got := strings.Join(ComputeSurface(c).Lines(), "\n") + "\n"
		tmp := filepath.Join(t.TempDir(), "c.json")
		if err := os.WriteFile(tmp, extractContract(t, data), 0o600); err != nil {
			t.Fatal(err)
		}
		cmd := exec.Command(py, "-m", "gluless", "surface", "--contract", tmp)
		cmd.Dir = filepath.Join(root, "sdk", "python")
		want, _ := cmd.CombinedOutput()
		if string(want) != got {
			t.Errorf("%s: surface differs\n--- python ---\n%s--- go ---\n%s", filepath.Base(f), want, got)
		}
	}
}

func TestSurfaceSecureDefaultsAndWorstEffect(t *testing.T) {
	data := []byte(`{"id":"s","ir_version":"0.1.0","goals":[{"id":"g","expression":"a.b == 1"}],"limits":[{"id":"l0","action_pattern":"allow *"}],
	 "utilities":[
	  {"id":"X.a.list","name":"a.list","namespace":"X","description":"","type":"read","side_effects":"read","transport":{"type":"openapi","method":"GET","path":"/a"}},
	  {"id":"X.a.scale","name":"a.scale","namespace":"X","description":"","type":"mutation","side_effects":"infrastructure","transport":{"type":"openapi","method":"POST","path":"/a/scale"}}]}`)
	c, viol := DecodeContract(data)
	if c == nil {
		t.Fatal(viol)
	}
	s := ComputeSurface(c)
	if !s.Valid || s.WorstAutonomousEffect() != "infrastructure" || len(s.AutonomousMutations()) != 1 {
		t.Fatalf("unexpected surface: %+v", s)
	}
}

// extractContract returns the "contract" member of a conformance fixture as JSON bytes.
func extractContract(t *testing.T, fixture []byte) []byte {
	t.Helper()
	var doc map[string]any
	if err := json.Unmarshal(fixture, &doc); err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(doc["contract"])
	if err != nil {
		t.Fatal(err)
	}
	return raw
}
