// SPDX-License-Identifier: AGPL-3.0-or-later
package router

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/QuantumNous/new-api/common"
	"github.com/QuantumNous/new-api/constant"
	"github.com/QuantumNous/new-api/middleware"
	"github.com/QuantumNous/new-api/model"
	"github.com/gin-gonic/gin"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
	"gorm.io/gorm/logger"
)

var supplyClient = &http.Client{
	Timeout:       28 * time.Second,
	Transport:     &http.Transport{},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

var supplyAction = regexp.MustCompile(`^(GET /overview|POST /(suppliers|keys|discover|publish|keys/[a-zA-Z0-9_-]+/(discover|probe))|PATCH /(suppliers|keys)/[a-zA-Z0-9_-]+)$`)

func supplyWorkspace(c *gin.Context) {
	c.Header("Cache-Control", "no-store")
	if _, ok := middleware.GetSessionAuthIdentity(c); !ok {
		c.AbortWithStatus(403)
		return
	}
	if c.Request.Method == http.MethodPost && c.Param("action") == "/trial-pack" {
		createTrialPack(c)
		return
	}
	key := os.Getenv("SUPPLY_ADMIN_TOKEN")
	if key == "" {
		c.AbortWithStatus(503)
		return
	}
	path := c.Param("action")
	if !supplyAction.MatchString(c.Request.Method + " " + path) {
		c.AbortWithStatus(404)
		return
	}
	body := http.MaxBytesReader(c.Writer, c.Request.Body, 1<<20)
	req, err := http.NewRequestWithContext(c.Request.Context(), c.Request.Method, "http://supply-controller:8088/api"+path, body)
	if err != nil {
		c.AbortWithStatus(400)
		return
	}
	req.Header.Set("Authorization", "Bearer "+key)
	req.Header.Set("Content-Type", "application/json")
	// Keep workspace writes out of the publish-to-overview window.
	if req.Method != http.MethodGet {
		supplyPublishLock.Lock()
		defer supplyPublishLock.Unlock()
	}
	res, err := supplyClient.Do(req)
	if err != nil {
		c.AbortWithStatus(503)
		return
	}
	defer res.Body.Close()
	if res.StatusCode >= 300 {
		status := res.StatusCode
		if status < 400 || status == 401 {
			status = 502
		}
		c.AbortWithStatus(status)
		return
	}
	if path == "/publish" && req.Method == http.MethodPost {
		var result map[string]json.RawMessage
		if !supplyJSON(res.Body, &result) || string(result["ok"]) != "true" {
			c.JSON(502, gin.H{"ok": false, "error": "publish_not_confirmed"})
			return
		}
		ctx, cancel := context.WithTimeout(context.WithoutCancel(req.Context()), 15*time.Second)
		defer cancel()
		report := syncSupply(ctx, key, os.Getenv("LITELLM_MASTER_KEY"), result["published"])
		result["channel_sync"], _ = json.Marshal(report)
		c.JSON(res.StatusCode, result)
		return
	}
	c.Header("Content-Type", "application/json")
	c.Status(res.StatusCode)
	_, _ = io.Copy(c.Writer, res.Body)
}

var supplyPublishLock sync.Mutex

func supplyJSON(r io.Reader, dst any) bool {
	const limit = 16 << 20
	data, err := io.ReadAll(io.LimitReader(r, limit+1))
	return err == nil && len(data) <= limit && json.Unmarshal(data, dst) == nil
}

type supplyReport struct {
	Status    string `json:"status"`
	Reason    string `json:"reason,omitempty"`
	Created   int    `json:"created"`
	Updated   int    `json:"updated"`
	Disabled  int    `json:"disabled"`
	Unchanged int    `json:"unchanged"`
}

func syncSupply(ctx context.Context, token, master string, published json.RawMessage) supplyReport {
	if strings.TrimSpace(master) == "" {
		return supplyReport{Status: "skipped", Reason: "missing_LITELLM_MASTER_KEY"}
	}
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, "http://supply-controller:8088/api/overview", nil)
	req.Header.Set("Authorization", "Bearer "+token)
	res, err := supplyClient.Do(req)
	if err != nil {
		return supplyReport{Status: "failed", Reason: "overview_unavailable"}
	}
	defer res.Body.Close()
	var count *int
	if res.StatusCode != 200 || json.Unmarshal(published, &count) != nil || count == nil || *count < 0 {
		return supplyReport{Status: "failed", Reason: "invalid_publish_or_overview"}
	}
	var overview json.RawMessage
	var metadata struct {
		Formats map[string]string `json:"published_formats"`
		Billing map[string]string `json:"published_billing"`
	}
	if !supplyJSON(res.Body, &overview) || json.Unmarshal(overview, &metadata) != nil {
		return supplyReport{Status: "failed", Reason: "invalid_overview"}
	}
	groups := supplyGroups(strings.NewReader(string(overview)), *count)
	if groups == nil {
		return supplyReport{Status: "failed", Reason: "invalid_published_groups"}
	}
	if err := syncClaudeBilling(metadata.Billing); err != nil {
		return supplyReport{Status: "failed", Reason: "billing_sync_failed"}
	}
	return reconcileSupply(model.DB.WithContext(ctx), master, groups, model.InitChannelCache, metadata.Formats)
}

func syncClaudeBilling(prices map[string]string) error {
	if len(prices) == 0 {
		return nil
	}
	updates := map[string]string{}
	for _, key := range []string{"billing_setting.billing_expr", "billing_setting.billing_mode", "GroupRatio"} {
		common.OptionMapRWMutex.RLock()
		raw := common.OptionMap[key]
		common.OptionMapRWMutex.RUnlock()
		values := map[string]interface{}{}
		if raw != "" && (json.Unmarshal([]byte(raw), &values) != nil || values == nil) {
			return errors.New("invalid billing options")
		}
		if key == "GroupRatio" {
			if values["default"] != float64(1) {
				return errors.New("incompatible base group")
			}
			values["distill"] = 4.0 / 3.0
		} else {
			for name, expression := range prices {
				if !vendorModel.MatchString(name) && name != "claude-fable-5-2" && name != "claude-opus-5-5" {
					return errors.New("unexpected billing model")
				}
				if key == "billing_setting.billing_mode" {
					values[name] = "tiered_expr"
				} else {
					values[name] = expression
				}
			}
		}
		encoded, err := json.Marshal(values)
		if err != nil {
			return err
		}
		updates[key] = string(encoded)
	}
	return model.UpdateOptionsBulk(updates)
}

func supplyGroups(body io.Reader, count int) []string {
	var overview struct {
		Published json.RawMessage `json:"published_groups"`
		Keys      []struct {
			ID, Purpose, Tier string
			Enabled           bool
			Models            []string
		} `json:"keys"`
		Monitoring []struct {
			ID      string `json:"key_id"`
			Blocked json.RawMessage
		} `json:"monitoring"`
		Alerts []struct {
			ID   string `json:"key_id"`
			Code string
		} `json:"alerts"`
	}
	if !supplyJSON(body, &overview) {
		return nil
	}
	groups := []string{}
	if overview.Published != nil {
		if json.Unmarshal(overview.Published, &groups) != nil || len(groups) > count || (len(groups) == 0) != (count == 0) {
			return nil
		}
		return groups
	}
	// Older controllers expose only key-level quarantine. Never guess which
	// models survived a partial quarantine: require an exact deployment count.
	if overview.Keys == nil || overview.Alerts == nil || len(overview.Keys) != len(overview.Monitoring) {
		return nil
	}
	if count == 0 {
		return groups
	}
	eligible := make(map[string]bool)
	for _, m := range overview.Monitoring {
		if _, dup := eligible[m.ID]; dup || m.ID == "" || m.Blocked == nil {
			return nil
		}
		eligible[m.ID] = string(m.Blocked) == "null"
	}
	for _, a := range overview.Alerts {
		if a.Code == "quarantined" {
			eligible[a.ID] = false
		}
	}
	for _, k := range overview.Keys {
		ok, found := eligible[k.ID]
		if !found {
			return nil
		}
		delete(eligible, k.ID)
		if !ok || !k.Enabled {
			continue
		}
		pool := k.Purpose + "-" + k.Tier
		if k.Purpose == "lab" {
			pool = "lab"
		}
		for _, name := range k.Models {
			groups = append(groups, pool+"/"+name)
		}
	}
	if len(groups) != count {
		return nil
	}
	return groups
}

const supplyTag = "supply-chain-sidecar:v1"

var supplyModel = regexp.MustCompile(`^[A-Za-z0-9_-][A-Za-z0-9_.:-]*(/[A-Za-z0-9_-][A-Za-z0-9_.:-]*)*$`)

var vendorModel = regexp.MustCompile(`^(coding-alpha|coding-beta|coding-delta|distill-gamma)/claude-[a-z0-9-]+$`)

// Match managed_runtime.group, not the unrelated static tier-* inventory.
func reconcileSupply(db *gorm.DB, master string, groups []string, refresh func(), formats ...map[string]string) supplyReport {
	pools := []string{"coding-vip", "coding-official", "distill-vip", "distill-official", "lab", "coding-alpha", "coding-beta", "coding-delta", "distill-gamma"}
	routes := make(map[string]map[string]string)
	for _, pool := range pools {
		routes[pool] = make(map[string]string)
	}
	for _, group := range groups {
		pool, name, _ := strings.Cut(group, "/")
		if routes[pool] == nil || len(name) > 200 || !supplyModel.MatchString(name) {
			return supplyReport{Status: "failed", Reason: "invalid_published_groups"}
		}
		if vendorModel.MatchString(group) {
			name = group
		} else if vendorModel.MatchString(name) || pool == "coding-alpha" || pool == "coding-beta" || pool == "coding-delta" || pool == "distill-gamma" {
			return supplyReport{Status: "failed", Reason: "invalid_vendor_alias"}
		}
		routes[pool][name] = group
	}
	report := supplyReport{Status: "ok"}
	// SQL traces must not contain a channel key, including on errors.
	err := db.Session(&gorm.Session{Logger: logger.Discard}).Transaction(func(tx *gorm.DB) error {
		for _, pool := range pools {
			name, tag, marker := "Supply / "+pool, supplyTag, supplyTag+":"+pool
			var rows []model.Channel
			if err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).Where("tag = ? AND remark = ?", tag, marker).Find(&rows).Error; err != nil {
				return err
			}
			var ch model.Channel
			if len(rows) > 0 {
				ch = rows[0]
				if len(rows) != 1 || ch.Name != name || *ch.Tag != tag || *ch.Remark != marker {
					return errors.New("ambiguous supply ownership")
				}
			}
			mapping := routes[pool]
			if len(mapping) == 0 {
				if ch.Id == 0 || ch.Status == common.ChannelStatusManuallyDisabled {
					continue
				}
				ch.Status = common.ChannelStatusManuallyDisabled
				if err := tx.Model(&ch).Update("status", ch.Status).Error; err != nil {
					return err
				}
				report.Disabled++
			} else {
				models := make([]string, 0, len(mapping))
				for m := range mapping {
					models = append(models, m)
				}
				sort.Strings(models)
				encoded, _ := json.Marshal(mapping)
				redirect, base, csv := string(encoded), "http://litellm:4000", strings.Join(models, ",")
				// Customer groups are not the internal LiteLLM model prefixes.
				group := pool
				switch pool {
				case "coding-official", "coding-alpha", "coding-beta", "coding-delta":
					group = "default"
				case "distill-official", "distill-gamma":
					group = "distill"
				case "lab":
					group = "lab-exp"
				}
				channelType := constant.ChannelTypeOpenAI
				if len(formats) > 0 && formats[0][pool] == "anthropic" {
					channelType = constant.ChannelTypeAnthropic
				}
				if ch.Status == common.ChannelStatusEnabled && ch.Type == channelType && ch.Key == master && ch.Group == group && ch.Models == csv && ch.ModelMapping != nil && *ch.ModelMapping == redirect && ch.BaseURL != nil && *ch.BaseURL == base {
					report.Unchanged++
					continue
				}
				ch.Name, ch.Tag, ch.Remark = name, &tag, &marker
				ch.Type, ch.Status, ch.BaseURL, ch.Key = channelType, common.ChannelStatusEnabled, &base, master
				ch.Group, ch.Models, ch.ModelMapping = group, csv, &redirect
				if ch.Id == 0 {
					ch.CreatedTime = time.Now().Unix()
					if err := tx.Create(&ch).Error; err != nil {
						return err
					}
					report.Created++
				} else {
					if err := tx.Model(&ch).Select("Type", "Status", "BaseURL", "Key", "Group", "Models", "ModelMapping").Updates(&ch).Error; err != nil {
						return err
					}
					report.Updated++
				}
			}
			if err := ch.UpdateAbilities(tx); err != nil {
				return err
			}
		}
		return nil
	})
	if err != nil {
		return supplyReport{Status: "failed", Reason: "channel_transaction_failed"}
	}
	if report.Created+report.Updated+report.Disabled > 0 {
		refresh()
	}
	return report
}
