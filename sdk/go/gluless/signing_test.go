package gluless

import (
	"encoding/hex"
	"testing"
)

func TestDIDKeyMatchesRFC8032Vector(t *testing.T) {
	seed, _ := hex.DecodeString("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
	s, err := NewSigner(seed)
	if err != nil {
		t.Fatal(err)
	}
	// The same seed the conformance VERIFY cases were signed with by the Python reference.
	if s.DID != "did:key:z6MktwupdmLXVVqTzCw4i46r4uGyosGXRnR3XjN4Zq7oMMsw" {
		t.Fatalf("did %s", s.DID)
	}
	pub, err := PublicKeyFromDID(s.DID)
	if err != nil || hex.EncodeToString(pub) != "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a" {
		t.Fatalf("public key round trip: %x %v", pub, err)
	}
}

func TestAttestationBindsRecord(t *testing.T) {
	s, _, err := GenerateSigner()
	if err != nil {
		t.Fatal(err)
	}
	att := s.Attest("c@sha256:aa", "run-1", "sha256:bb", "satisfied")
	if who, err := VerifyAttestation(att, "c@sha256:aa", "run-1", "sha256:bb", "satisfied"); err != nil || who != s.DID {
		t.Fatalf("valid attestation rejected: %v", err)
	}
	if _, err := VerifyAttestation(att, "c@sha256:aa", "run-1", "sha256:cc", "satisfied"); err == nil {
		t.Fatal("other head must fail")
	}
	bad := map[string]any{"signer": att["signer"], "payload": att["payload"], "signature": "AAAA"}
	if _, err := VerifyAttestation(bad, "c@sha256:aa", "run-1", "sha256:bb", "satisfied"); err == nil {
		t.Fatal("bad signature must fail")
	}
}

func TestUnprovenRuleAndGoal(t *testing.T) {
	c, v := DecodeContract([]byte(`{"id":"u","goals":[{"id":"g","expression":"unproven a.b == 1"}],
	 "limits":[{"id":"l0","action_pattern":"allow *"},{"id":"l1","action_pattern":"unproven Svc.restart"}],
	 "utilities":[{"id":"Svc.restart","name":"restart","namespace":"Svc","description":"","type":"mutation","side_effects":"update",
	   "transport":{"type":"openapi","method":"POST","path":"/r"}}]}`))
	if len(v) > 0 {
		t.Fatal(v)
	}
	if Evaluate(c, &c.Utilities[0]).Effect != EffectUnproven {
		t.Fatal("unproven rule must mark the utility")
	}
	if !IsUnprovenGoal(c.Goals[0].Expression) {
		t.Fatal("goal marker not detected")
	}
	if ok, err := EvaluateGoal(c.Goals[0].Expression, map[string]any{"a": map[string]any{"b": int64(1)}}); err != nil || !ok {
		t.Fatalf("marked goal must still evaluate: %v %v", ok, err)
	}
	rep := Verify(c, map[string]any{"run_id": "r", "contract_ref": "x", "status": "satisfied", "evidence": []any{}})
	found := false
	for _, f := range rep.Failed() {
		if f == "UNPROVEN" {
			found = true
		}
	}
	if !found {
		t.Fatalf("UNPROVEN must fail for a satisfied record with an unproven goal: %v", rep.Lines())
	}
}
