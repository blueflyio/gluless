package gluless

// Runtime identity and attestation signing. Mirrors sdk/python/gluless/signing.py:
// Ed25519 (crypto/ed25519) over the IR canonical form of
// {"contract", "run", "ledger_head", "status"}; the identity is a W3C did:key
// (multicodec ed25519-pub 0xed01, base58btc). Keys never live in the
// repository: a Signer is loaded from a 32-byte seed file named by
// GLULESS_SIGNING_KEY_FILE.

import (
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"errors"
	"math/big"
	"os"
	"strings"
)

const EnvSigningKeyFile = "GLULESS_SIGNING_KEY_FILE"

var ed25519Multicodec = []byte{0xed, 0x01}

const b58Alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

// SigningError: a key could not be loaded, or an attestation is malformed or does not verify.
type SigningError struct{ Msg string }

func (e *SigningError) Error() string { return e.Msg }

func b58encode(raw []byte) string {
	n := new(big.Int).SetBytes(raw)
	base := big.NewInt(58)
	mod := new(big.Int)
	var out []byte
	for n.Sign() > 0 {
		n.DivMod(n, base, mod)
		out = append([]byte{b58Alphabet[mod.Int64()]}, out...)
	}
	for _, b := range raw {
		if b != 0 {
			break
		}
		out = append([]byte{'1'}, out...)
	}
	return string(out)
}

func b58decode(s string) ([]byte, error) {
	n := new(big.Int)
	base := big.NewInt(58)
	for _, ch := range s {
		idx := strings.IndexRune(b58Alphabet, ch)
		if idx < 0 {
			return nil, &SigningError{"not base58btc: " + s}
		}
		n.Mul(n, base)
		n.Add(n, big.NewInt(int64(idx)))
	}
	raw := n.Bytes()
	pad := 0
	for pad < len(s) && s[pad] == '1' {
		pad++
	}
	return append(make([]byte, pad), raw...), nil
}

// DIDFromPublicKey is the did:key of an Ed25519 public key.
func DIDFromPublicKey(pub ed25519.PublicKey) string {
	return "did:key:z" + b58encode(append(append([]byte{}, ed25519Multicodec...), pub...))
}

// PublicKeyFromDID decodes an Ed25519 did:key.
func PublicKeyFromDID(did string) (ed25519.PublicKey, error) {
	if !strings.HasPrefix(did, "did:key:z") {
		return nil, &SigningError{"not a did:key with base58btc multibase: " + did}
	}
	raw, err := b58decode(strings.TrimPrefix(did, "did:key:z"))
	if err != nil {
		return nil, err
	}
	if len(raw) != 34 || raw[0] != 0xed || raw[1] != 0x01 {
		return nil, &SigningError{"not an Ed25519 did:key: " + did}
	}
	return ed25519.PublicKey(raw[2:]), nil
}

func signingPayload(contractRef, run, ledgerHead, status string) map[string]any {
	return map[string]any{"contract": contractRef, "run": run, "ledger_head": ledgerHead, "status": status}
}

// Signer holds an Ed25519 private key and signs attestations as its did:key.
type Signer struct {
	key ed25519.PrivateKey
	DID string
}

// NewSigner builds a Signer from a 32-byte seed.
func NewSigner(seed []byte) (*Signer, error) {
	if len(seed) != ed25519.SeedSize {
		return nil, &SigningError{"an Ed25519 seed is 32 bytes"}
	}
	key := ed25519.NewKeyFromSeed(seed)
	return &Signer{key: key, DID: DIDFromPublicKey(key.Public().(ed25519.PublicKey))}, nil
}

// GenerateSigner makes a fresh identity and returns its seed for the operator to store.
func GenerateSigner() (*Signer, []byte, error) {
	seed := make([]byte, ed25519.SeedSize)
	if _, err := rand.Read(seed); err != nil {
		return nil, nil, err
	}
	s, err := NewSigner(seed)
	return s, seed, err
}

// SignerFromEnv loads the seed file named by GLULESS_SIGNING_KEY_FILE, or nil when unset.
func SignerFromEnv() (*Signer, error) {
	path := strings.TrimSpace(os.Getenv(EnvSigningKeyFile))
	if path == "" {
		return nil, nil
	}
	seed, err := os.ReadFile(path)
	if err != nil {
		return nil, &SigningError{"cannot read signing key file"}
	}
	return NewSigner(seed)
}

// Attest signs (contract, run, ledger_head, status) as this identity.
func (s *Signer) Attest(contractRef, run, ledgerHead, status string) map[string]any {
	payload := signingPayload(contractRef, run, ledgerHead, status)
	sig := ed25519.Sign(s.key, []byte(canonical(payload, true)))
	return map[string]any{"signer": s.DID, "payload": payload, "signature": base64.RawURLEncoding.EncodeToString(sig)}
}

// VerifyAttestation returns the signer DID when the attestation is well formed,
// names exactly this record and its signature verifies.
func VerifyAttestation(att any, contractRef, run string, ledgerHead, status any) (string, error) {
	m, ok := att.(map[string]any)
	if !ok || len(m) != 3 || m["signer"] == nil || m["payload"] == nil || m["signature"] == nil {
		return "", &SigningError{"attestation must have exactly signer, payload, signature"}
	}
	payload, ok := m["payload"].(map[string]any)
	if !ok || len(payload) != 4 {
		return "", &SigningError{"attestation payload must have exactly contract, run, ledger_head, status"}
	}
	expected := signingPayload(contractRef, run, strOf(ledgerHead), strOf(status))
	var diff []string
	for _, k := range []string{"contract", "run", "ledger_head", "status"} {
		v, present := payload[k]
		if !present || v != expected[k] {
			diff = append(diff, k)
		}
	}
	if len(diff) > 0 {
		return "", &SigningError{"attestation payload does not name this record: " + strings.Join(diff, ", ")}
	}
	signer, _ := m["signer"].(string)
	pub, err := PublicKeyFromDID(signer)
	if err != nil {
		return "", err
	}
	sigText, _ := m["signature"].(string)
	if sigText == "" || strings.HasSuffix(sigText, "=") {
		return "", &SigningError{"signature must be base64url without padding"}
	}
	sig, err := base64.RawURLEncoding.DecodeString(sigText)
	if err != nil {
		return "", &SigningError{"signature is not base64url"}
	}
	if len(sig) != ed25519.SignatureSize || !ed25519.Verify(pub, []byte(canonical(payload, true)), sig) {
		return "", &SigningError{"signature does not verify for the named signer"}
	}
	return signer, nil
}

var errUnsigned = errors.New("record is unsigned")
