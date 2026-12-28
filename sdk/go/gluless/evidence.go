package gluless

import (
	"fmt"
	"strings"
	"time"
)

// Evidence is a content-addressed claim: Digest (the IR canonical form, the
// one every digest uses) over kind, claim, source and provenance. observed_at
// is not covered. An integrity digest, not a signature; signing belongs to an
// external store.
type Evidence struct {
	ID         string            `json:"id"`
	Kind       string            `json:"kind"`
	Claim      map[string]any    `json:"claim"`
	Source     map[string]any    `json:"source"`
	ObservedAt string            `json:"observed_at"`
	Digest     string            `json:"digest"`
	Provenance map[string]string `json:"provenance"`
}

// EvidenceFormat versions the evidence digest rule. It is carried in every
// item's provenance and covered by its digest; records without it (written
// before this format) are refused by Verify and Resume, never misread.
const EvidenceFormat = "3"

func buildEvidence(kind string, claim map[string]any, utility, runID, contractID, contractRef, prev string, invocation map[string]any) Evidence {
	source := map[string]any{"utility": utility}
	for k, v := range invocation {
		if !invocationKeys[k] {
			panic(fmt.Sprintf("invocation key %q is reserved or unknown; allowed: action, inputs, step", k))
		}
		source[k] = v
	}
	prov := map[string]string{"run": runID, "contract": contractID, "evidence_format": EvidenceFormat}
	if contractRef != "" {
		prov["contract_ref"] = contractRef
	}
	if prev != "" {
		// Hash chain: the previous evidence's digest (or the run's genesis).
		prov["prev"] = prev
	}
	digest := evidenceDigest(kind, claim, source, prov)
	return Evidence{
		ID: evidenceID(digest), Kind: kind, Claim: claim, Source: source,
		ObservedAt: time.Now().UTC().Format("2006-01-02T15:04:05Z"), Digest: digest, Provenance: prov,
	}
}

func (e Evidence) model() map[string]any {
	prov := map[string]any{}
	for k, v := range e.Provenance {
		prov[k] = v
	}
	return map[string]any{
		"id": e.ID, "kind": e.Kind, "claim": e.Claim, "source": e.Source,
		"observed_at": e.ObservedAt, "digest": e.Digest, "provenance": prov,
	}
}

// evidenceDigest is 'sha256:<hex>' over the IR canonical form of the four
// content fields, byte-identical to the reference runtime.
func evidenceDigest(kind string, claim, source map[string]any, prov map[string]string) string {
	p := map[string]any{}
	for k, v := range prov {
		p[k] = v
	}
	return Digest(map[string]any{"kind": kind, "claim": claim, "source": source, "provenance": p})
}

// evidenceID is "evidence:" plus the first 16 hex digits of a
// "sha256:<64 hex>" digest. Any other shape is refused (a panic: the runtime
// only passes digests it computed), never trimmed, as in the reference runtime.
func evidenceID(digest string) string {
	if !isSHA256Digest(digest) {
		panic(fmt.Sprintf("not a sha256 digest: %q", digest))
	}
	return "evidence:" + digest[len("sha256:"):][:16]
}

func isSHA256Digest(d string) bool {
	if !strings.HasPrefix(d, "sha256:") || len(d) != len("sha256:")+64 {
		return false
	}
	for _, c := range d[len("sha256:"):] {
		if !('0' <= c && c <= '9' || 'a' <= c && c <= 'f') {
			return false
		}
	}
	return true
}

// invocationKeys are the keys an invocation may add to an evidence source;
// "utility" and anything else belong to the builder and are never overwritten.
var invocationKeys = map[string]bool{"step": true, "inputs": true, "action": true, "tokens": true}

// ledgerGenesis is the prev of a run's first evidence: it binds the chain to
// one run of one contract.
func ledgerGenesis(contractRef, runID string) string {
	return Digest(map[string]any{"contract": contractRef, "run": runID, "ledger": "genesis"})
}
