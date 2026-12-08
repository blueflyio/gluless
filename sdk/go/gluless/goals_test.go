package gluless

import "testing"

// Reference results from the Python runtime's goal language (gluless.goals);
// "syntax" means the expression is refused before any I/O.
const goalState = `{"a": 1, "b": "x", "c": true, "d": null, "e": [{"s": "up"}, {"s": "up"}], "f": [], "g": {"valid": true}, "h": 2.5, "i": "1", "resp": {"schema": {"valid": true}}, "k-1": 3, "v": {"x": {"y": "up.v1"}}}`

var goalCases = []struct {
	expr string
	want any
}{
	{"a == 1", true}, {"a == 1.0", true}, {"a != 2", true}, {"a < 2", true}, {"a >= 1", true},
	{"b == x", true}, {"b == 'x'", true}, {`b == "x"`, true}, {"c == true", true}, {"c == 1", false},
	{"a == true", false}, {"d == null", true}, {"exists d", true}, {"d observed", true}, {"exists zz", false},
	{"zz != 1", false}, {"all e: s == up", true}, {"all f: s == up", false}, {"g valid", true},
	{"resp.schema valid", true}, {"h > 2", true}, {"i == 1", false}, {"i < 2", false}, {"k-1 == 3", true},
	{"v.x.y == up.v1", true}, {"a == 1 and b == x", true}, {"a == 1\nb == x", true},
	{"a == 1\n\nand b == x", true}, {"\n a == 1 \n", true},
	{"a ==", "syntax"}, {"== 1", "syntax"}, {"a == 1 and", "syntax"}, {"a == 1 b == x", "syntax"},
	{"exists", "syntax"}, {"all e s == up", "syntax"}, {"a.valid", "syntax"}, {"a == and", "syntax"},
	{"a == true1", false}, {"a == -1e0", false}, {"a<=1", true}, {"a == +1", true}, {"h == 2.5e0", true},
	{"a == .5", false}, {"a == 1.", true}, {"x.y . z == 1", false}, {"a==1and b==x", "syntax"},
	{"allx == 1", false}, {"a == null1", false}, {`b == 'x"`, "syntax"}, {"a = 1", "syntax"},
	{"", "syntax"}, {"   ", "syntax"},
}

func TestGoalLanguageMatchesReference(t *testing.T) {
	state, err := decodeJSON([]byte(goalState))
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range goalCases {
		got, err := EvaluateGoal(c.expr, state)
		var res any = got
		if err != nil {
			res = "syntax"
		}
		if res != c.want {
			t.Errorf("%q: got %v, want %v", c.expr, res, c.want)
		}
	}
}

// Digests computed by the Python runtime (gluless.ir). Byte-for-byte parity
// is what lets a contract reference or an approval cross runtimes.
func TestDigestParityWithReference(t *testing.T) {
	doc := `{"id":"ü-ç","goals":[{"id":"g","expression":"a == \"é\""}],"limits":[],"utilities":[{"id":"N.a.b","name":"a.b","namespace":"N","description":"ünï <&>   x","type":"read","side_effects":"read","cost":3,"transport":{"type":"openapi","method":"GET","path":"/a","responses":{"200":{"type":"number","minimum":1.5,"maximum":1e20,"multipleOf":0.0001}}}}]}`
	c, v := DecodeContract([]byte(doc))
	if v != nil {
		t.Fatal(v)
	}
	if got, want := c.Ref(), "ü-ç@sha256:e9a0adecae7358e735d6ca1cd60a35d90328ccb7a139a047a582926d63824d35"; got != want {
		t.Errorf("contract ref %s, want %s", got, want)
	}
	a := Approval{Contract: "c@sha256:x", Action: "sha256:y", Utility: "u", Decision: "approved", Approver: "z"}
	if got, want := Digest(a.Model()), "sha256:160962e1f9b351296a6dd7aa73ce205feb56f144d3002cdc86a13f788844bb4c"; got != want {
		t.Errorf("approval digest %s, want %s", got, want)
	}
}
