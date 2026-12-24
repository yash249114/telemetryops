package main

import (
	"crypto/sha256"
	"encoding/hex"
	"regexp"
	"strings"
)

const redacted = "[redacted]"

var (
	secretKey = regexp.MustCompile(`(?i)pass(word|wd|phrase)?$|secret|token|api[-_]?key|private[-_]?key|authorization|cookie|credential|session[-_]?id|^(card|cvv|cvc|ssn)`)

	secretValues = regexp.MustCompile(strings.Join([]string{
		`-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----|$)`,
		`eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*`,          // JWT
		`gh[pousr]_\w{20,}|github_pat_\w{20,}`,     // GitHub
		`sk-[\w-]{16,}|[srp]k_(live|test)_\w{10,}`, // Anthropic, OpenAI, Stripe
		`xox[a-z]-[\w-]{10,}|xapp-[\w-]{10,}`,      // Slack
		`(AKIA|ASIA)[0-9A-Z]{16}`,                  // AWS
		`AIza[\w-]{30,}`,                           // Google
		`tops_[\w-]{20,}`,                          // our own keys
	}, "|"))
	bearer     = regexp.MustCompile(`(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}`)
	urlLogin   = regexp.MustCompile(`(\w+://[^\s:/@]*):[^\s/@]+@`)
	assignment = regexp.MustCompile(`(?i)\b([\w-]*(?:password|passwd|secret|token|api[-_]?key)["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;&"']+)`)
)

func clean(s string) string {
	s = strings.ToValidUTF8(strings.ReplaceAll(s, "\x00", ""), "") // Postgres refuses NUL in jsonb
	s = secretValues.ReplaceAllString(s, redacted)
	s = bearer.ReplaceAllString(s, "$1 "+redacted)
	s = urlLogin.ReplaceAllString(s, "$1:"+redacted+"@")
	return assignment.ReplaceAllString(s, "${1}"+redacted)
}

func cleanAny(v any) any {
	switch v := v.(type) {
	case string:
		return clean(v)
	case []any:
		for i := range v {
			v[i] = cleanAny(v[i])
		}
	case map[string]any:
		out := make(map[string]any, len(v))
		for k, item := range v {
			if secretKey.MatchString(k) {
				out[clean(k)] = redacted
			} else {
				out[clean(k)] = cleanAny(item)
			}
		}
		return out
	}
	return v
}

func (e *Event) redact() {
	e.Type, e.Message, e.Stack = clean(e.Type), clean(e.Message), clean(e.Stack)
	e.Fingerprint, e.Timestamp = clean(e.Fingerprint), clean(e.Timestamp)
	if e.Context != nil {
		e.Context = cleanAny(e.Context).(map[string]any)
	}
}

var (
	variable = regexp.MustCompile(`[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}|0x[0-9a-fA-F]+|\b[0-9a-fA-F]{12,}\b|\d+|"[^"]*"|'[^']*'`)
	position = regexp.MustCompile(`:\d+(:\d+)?\)?$`)
	frame    = regexp.MustCompile(`^\s*(at |File ")`)
	library  = regexp.MustCompile(`node_modules|site-packages|node:internal|\(internal/|<anonymous>`)
)

// fingerprint groups events that are the same problem: same type, same message
// apart from ids and numbers, same place in the application's own code.
func (e *Event) fingerprint() string {
	parts := []string{e.Fingerprint}
	if e.Fingerprint == "" {
		message, _, _ := strings.Cut(e.Message, "\n")
		parts = []string{e.Type, variable.ReplaceAllString(message, "*"), topFrame(e.Stack)}
	}
	sum := sha256.Sum256([]byte(strings.Join(parts, "\x00")))
	return hex.EncodeToString(sum[:16])
}

func topFrame(stack string) string {
	for line := range strings.Lines(stack) {
		if frame.MatchString(line) && !library.MatchString(line) {
			// Line numbers move with every release, so they do not count.
			return position.ReplaceAllString(strings.TrimSpace(line), "")
		}
	}
	return ""
}
