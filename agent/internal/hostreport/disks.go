// SPDX-License-Identifier: AGPL-3.0-or-later

package hostreport

import (
	"context"
	"encoding/json"
	"errors"
	"regexp"
	"strings"
)

// Disk is one drive's health as SMART reports it. Serial numbers are left
// out on purpose.
type Disk struct {
	Device string `json:"device"`
	Type   string `json:"type"` // smartctl's device type: sat, nvme, scsi, ...
	Model  string `json:"model"`
	// Passed is SMART's overall verdict; nil when the drive gave none.
	Passed *bool `json:"passed"`
	// ATA counters (sectors), -1 when the drive doesn't report them.
	Reallocated   int `json:"reallocated"`
	Pending       int `json:"pending"`
	Uncorrectable int `json:"uncorrectable"`
	// NVMe: media errors, wear in percent of rated life (may pass 100) and
	// the critical warning bits; -1 when not reported.
	MediaErrors     int     `json:"media_errors"`
	PercentUsed     int     `json:"percent_used"`
	CriticalWarning int     `json:"critical_warning"`
	TempC           float64 `json:"temp_c"`
	PowerOnHours    int     `json:"power_on_hours"`
	// Error says why the drive couldn't be read (often a USB adapter that
	// doesn't pass SMART through).
	Error string `json:"error,omitempty"`
}

const maxDisks = 16

var (
	reDevice = regexp.MustCompile(`^/dev/[A-Za-z0-9/_-]{1,64}$`)
	reDType  = regexp.MustCompile(`^[a-z0-9,_+-]{1,32}$`)
)

type smartScan struct {
	Devices []struct {
		Name string `json:"name"`
		Type string `json:"type"`
	} `json:"devices"`
}

type smartOut struct {
	Smartctl struct {
		ExitStatus int `json:"exit_status"`
		Messages   []struct {
			String   string `json:"string"`
			Severity string `json:"severity"`
		} `json:"messages"`
	} `json:"smartctl"`
	ModelName   string `json:"model_name"`
	SmartStatus *struct {
		Passed bool `json:"passed"`
	} `json:"smart_status"`
	Attributes *struct {
		Table []struct {
			ID  int `json:"id"`
			Raw struct {
				Value int64 `json:"value"`
			} `json:"raw"`
		} `json:"table"`
	} `json:"ata_smart_attributes"`
	NVMe *struct {
		CriticalWarning int   `json:"critical_warning"`
		PercentageUsed  int   `json:"percentage_used"`
		MediaErrors     int64 `json:"media_errors"`
	} `json:"nvme_smart_health_information_log"`
	Temperature *struct {
		Current float64 `json:"current"`
	} `json:"temperature"`
	PowerOnTime *struct {
		Hours int `json:"hours"`
	} `json:"power_on_time"`
}

// disks reads every drive smartctl finds. Needs root, so only the executor
// reads them.
func (r *Reader) disks(ctx context.Context) ([]Disk, error) {
	out, err := r.Run.Run(ctx, "smartctl", "--scan-open", "--json")
	if err != nil && missing(err) {
		return nil, errors.New("smartctl isn't installed (install smartmontools to see disk health)")
	}
	var scan smartScan
	if jerr := json.Unmarshal(out, &scan); jerr != nil {
		return nil, errors.New("couldn't list the drives with smartctl --scan-open")
	}
	disks := []Disk{}
	seen := map[string]bool{}
	for _, d := range scan.Devices {
		if len(disks) >= maxDisks {
			break
		}
		if !reDevice.MatchString(d.Name) || !reDType.MatchString(d.Type) || seen[d.Name] {
			continue
		}
		seen[d.Name] = true
		disks = append(disks, r.disk(ctx, d.Name, d.Type))
	}
	return disks, nil
}

func (r *Reader) disk(ctx context.Context, device, dtype string) Disk {
	d := Disk{Device: device, Type: dtype, Reallocated: -1, Pending: -1, Uncorrectable: -1,
		MediaErrors: -1, PercentUsed: -1, CriticalWarning: -1}
	// smartctl's exit status is a bit mask that is non-zero for a failing
	// drive too, so the JSON decides, not the error.
	out, _ := r.Run.Run(ctx, "smartctl", "--json", "--info", "--health", "--attributes", "--device="+dtype, device)
	var s smartOut
	if err := json.Unmarshal(out, &s); err != nil {
		d.Error = "smartctl gave no readable answer"
		return d
	}
	d.Model = clip(s.ModelName, 80)
	if s.Smartctl.ExitStatus&0x3 != 0 {
		msg := "couldn't read SMART (a USB adapter may not pass it through)"
		for _, m := range s.Smartctl.Messages {
			if m.Severity == "error" && m.String != "" {
				msg = clip(strings.TrimSpace(m.String), 160)
				break
			}
		}
		d.Error = msg
		return d
	}
	if s.SmartStatus != nil {
		passed := s.SmartStatus.Passed
		d.Passed = &passed
	}
	if s.Attributes != nil {
		for _, a := range s.Attributes.Table {
			v := int(a.Raw.Value & 0xffffffff) // some drives pack more into the high bytes
			switch a.ID {
			case 5:
				d.Reallocated = v
			case 197:
				d.Pending = v
			case 198:
				d.Uncorrectable = v
			}
		}
	}
	if s.NVMe != nil {
		d.MediaErrors = int(s.NVMe.MediaErrors)
		d.PercentUsed = s.NVMe.PercentageUsed
		d.CriticalWarning = s.NVMe.CriticalWarning
	}
	if s.Temperature != nil {
		d.TempC = s.Temperature.Current
	}
	if s.PowerOnTime != nil {
		d.PowerOnHours = s.PowerOnTime.Hours
	}
	return d
}
