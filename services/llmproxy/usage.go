package main

import (
	"bytes"
	"encoding/json"
)

// Price is USD per million tokens.
type Price struct {
	Input        float64 `json:"input"`
	CacheWrite5m float64 `json:"cache_write_5m"`
	CacheWrite1h float64 `json:"cache_write_1h"`
	CacheRead    float64 `json:"cache_read"`
	Output       float64 `json:"output"`
}

type Usage struct {
	Input      int64 `json:"input_tokens"`
	CacheWrite int64 `json:"cache_creation_input_tokens"`
	CacheRead  int64 `json:"cache_read_input_tokens"`
	Output     int64 `json:"output_tokens"`
	Creation   struct {
		Hour int64 `json:"ephemeral_1h_input_tokens"`
	} `json:"cache_creation"`
}

func (u Usage) In() int64 { return u.Input + u.CacheWrite + u.CacheRead }

func (p Price) Cost(u Usage) float64 {
	return (float64(u.Input)*p.Input +
		float64(u.CacheWrite-u.Creation.Hour)*p.CacheWrite5m +
		float64(u.Creation.Hour)*p.CacheWrite1h +
		float64(u.CacheRead)*p.CacheRead +
		float64(u.Output)*p.Output) / 1e6
}

// meter reads token usage from a response while it is being relayed.
type meter struct {
	stream   bool
	pending  []byte
	usage    Usage
	model    string
	complete bool
}

type message struct {
	Type    string          `json:"type"`
	Model   string          `json:"model"`
	Usage   json.RawMessage `json:"usage"`
	Message *message        `json:"message"`
}

func (m *meter) Write(p []byte) {
	m.pending = append(m.pending, p...)
	if !m.stream {
		return
	}
	for {
		line, rest, found := bytes.Cut(m.pending, []byte("\n"))
		if !found {
			return
		}
		m.pending = rest
		if data, ok := bytes.CutPrefix(line, []byte("data:")); ok {
			m.read(data)
		}
	}
}

func (m *meter) read(data []byte) {
	var msg message
	if json.Unmarshal(data, &msg) != nil {
		return
	}
	if msg.Message != nil {
		m.model = msg.Message.Model
		json.Unmarshal(msg.Message.Usage, &m.usage)
	}
	if msg.Model != "" {
		m.model = msg.Model
	}
	// Stream totals are cumulative, so later values replace earlier ones.
	json.Unmarshal(msg.Usage, &m.usage)
	if msg.Type == "message" || msg.Type == "message_stop" {
		m.complete = true
	}
}

func (m *meter) result() (Usage, string, bool) {
	if !m.stream {
		m.read(m.pending)
	}
	return m.usage, m.model, m.complete
}
