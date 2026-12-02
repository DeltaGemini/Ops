// SPDX-License-Identifier: AGPL-3.0-or-later

package metrics

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"strconv"
	"strings"
)

// HTTPSource reads one number from a JSON endpoint, for sensors neither
// Glances nor the kernel can see (for example a fan driven by a separate
// controller that reports its PWM duty).
type HTTPSource struct {
	Label string  `json:"name"`
	Kind  string  `json:"kind"`  // "fan" or "temperature"
	Unit  string  `json:"unit"`  // fans: "rpm" or "%"; temperatures: "C" or "F"
	URL   string  `json:"url"`   // GET only
	Field string  `json:"field"` // dot path to the number, e.g. "fan.duty"
	Max   float64 `json:"max,omitempty"`
}

func (s *HTTPSource) Name() string { return "http:" + s.Label }

// ParseHTTPSources reads the OPS_METRIC_SOURCES JSON list.
func ParseHTTPSources(raw string) ([]*HTTPSource, error) {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return nil, nil
	}
	var list []*HTTPSource
	dec := json.NewDecoder(strings.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&list); err != nil {
		return nil, fmt.Errorf("OPS_METRIC_SOURCES must be a JSON list: %w", err)
	}
	if len(list) > 16 {
		return nil, errors.New("OPS_METRIC_SOURCES allows at most 16 sources")
	}
	for i, s := range list {
		if s.Label == "" || len(s.Label) > 64 {
			return nil, fmt.Errorf("source %d needs a name of 1 to 64 characters", i+1)
		}
		u, err := url.Parse(s.URL)
		if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
			return nil, fmt.Errorf("source %q needs an http:// or https:// url", s.Label)
		}
		if u.User != nil {
			return nil, fmt.Errorf("source %q: put no credentials in the url", s.Label)
		}
		if s.Field == "" {
			return nil, fmt.Errorf("source %q needs a field (dot path to the number)", s.Label)
		}
		switch s.Kind {
		case "fan":
			if s.Unit == "" {
				s.Unit = "rpm"
			}
			if s.Unit != "rpm" && s.Unit != "%" {
				return nil, fmt.Errorf("fan source %q: unit must be rpm or %%", s.Label)
			}
			if s.Unit == "%" && s.Max == 0 {
				s.Max = 100
			}
		case "temperature":
			if s.Unit == "" {
				s.Unit = "C"
			}
			if s.Unit != "C" && s.Unit != "F" {
				return nil, fmt.Errorf("temperature source %q: unit must be C or F", s.Label)
			}
		default:
			return nil, fmt.Errorf("source %q: kind must be fan or temperature", s.Label)
		}
	}
	return list, nil
}

// lookup follows a dot path through decoded JSON. Numeric path parts index
// into lists.
func lookup(v any, path string) (float64, error) {
	for _, part := range strings.Split(path, ".") {
		switch node := v.(type) {
		case map[string]any:
			next, ok := node[part]
			if !ok {
				return 0, fmt.Errorf("field %q not found", path)
			}
			v = next
		case []any:
			i, err := strconv.Atoi(part)
			if err != nil || i < 0 || i >= len(node) {
				return 0, fmt.Errorf("field %q not found", path)
			}
			v = node[i]
		default:
			return 0, fmt.Errorf("field %q not found", path)
		}
	}
	switch n := v.(type) {
	case float64:
		if !finite(n) {
			return 0, fmt.Errorf("field %q is not a number", path)
		}
		return n, nil
	case string: // some controllers report numbers as strings
		f, err := strconv.ParseFloat(strings.TrimSuffix(strings.TrimSpace(n), "%"), 64)
		if err != nil || !finite(f) {
			return 0, fmt.Errorf("field %q is not a number", path)
		}
		return f, nil
	}
	return 0, fmt.Errorf("field %q is not a number", path)
}

func (s *HTTPSource) Collect(ctx context.Context, m *Metrics) error {
	var body any
	if err := getJSON(ctx, s.URL, &body); err != nil {
		return err
	}
	v, err := lookup(body, s.Field)
	if err != nil {
		return err
	}
	switch s.Kind {
	case "fan":
		m.Fans = append(m.Fans, Reading{Label: s.Label, Value: round(v, 1), Unit: s.Unit, Max: s.Max})
	case "temperature":
		max := s.Max
		if s.Unit == "F" {
			v = (v - 32) * 5 / 9
			if max > 0 {
				max = (max - 32) * 5 / 9
			}
		}
		m.Temps = append(m.Temps, Reading{Label: s.Label, Value: round(v, 1), Unit: "C", Max: round(max, 1)})
	}
	return nil
}
