package gluless

import (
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

func evidenceID(digest string) string {
	return "evidence:" + strings.TrimPrefix(digest, "sha256:")[:16]
}

// ledgerGenesis is the prev of a run's first evidence: it binds the chain to
// one run of one contract.
func ledgerGenesis(contractRef, runID string) string {
	return Digest(map[string]any{"contract": contractRef, "run": runID, "ledger": "genesis"})
}
