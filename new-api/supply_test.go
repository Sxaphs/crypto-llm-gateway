// SPDX-License-Identifier: AGPL-3.0-or-later
package router

import (
	"context"
	"io"
	"net/http"
	"strings"
	"testing"

	"github.com/QuantumNous/new-api/model"
	"github.com/glebarez/sqlite"
	"github.com/stretchr/testify/require"
	"gorm.io/gorm"
)

func TestSupplyReconcile(t *testing.T) {
	db, err := gorm.Open(sqlite.Open(":memory:"), &gorm.Config{})
	require.NoError(t, err)
	sql, err := db.DB()
	require.NoError(t, err)
	defer sql.Close()
	sql.SetMaxOpenConns(1)
	require.NoError(t, db.AutoMigrate(&model.Channel{}, &model.Ability{}))
	manual := model.Channel{Name: "Supply / coding-vip", Key: "manual", Group: "default", Models: "m"}
	require.NoError(t, db.Create(&manual).Error)
	refreshed := 0
	run := func(key string, groups ...string) supplyReport {
		return reconcileSupply(db, key, groups, func() { refreshed++ })
	}
	groups := []string{"coding-vip/z", "coding-vip/org/m", "lab/z", "distill-official/z", "coding-vip/z"}
	require.Equal(t, supplyReport{Status: "ok", Created: 3}, run("mock", groups...))
	require.Equal(t, supplyReport{Status: "ok", Unchanged: 3}, run("mock", groups...))
	require.Equal(t, 1, refreshed)
	var ch model.Channel
	require.NoError(t, db.Where("remark = ?", supplyTag+":coding-vip").First(&ch).Error)
	require.Equal(t, "org/m,z", ch.Models)
	require.Equal(t, `{"org/m":"coding-vip/org/m","z":"coding-vip/z"}`, *ch.ModelMapping)
	require.Equal(t, "http://litellm:4000", *ch.BaseURL)
	require.Equal(t, "failed", run("mock", "lab/x,y").Status)
	require.Equal(t, "failed", run("mock", "default/z").Status)
	require.Equal(t, supplyReport{Status: "ok", Updated: 1, Disabled: 2}, run("rotated", "coding-vip/z"))
	var active []model.Ability
	require.NoError(t, db.Where("enabled = ?", true).Find(&active).Error)
	require.Len(t, active, 1)
	require.Equal(t, "coding-vip", active[0].Group)
	require.Equal(t, "z", active[0].Model)
	require.Equal(t, 1, run("mock").Disabled)
	require.Equal(t, 1, run("mock", "coding-vip/new").Updated)
	require.NoError(t, db.Exec(`CREATE TRIGGER fail_insert BEFORE INSERT ON abilities BEGIN SELECT RAISE(ABORT, 'test'); END`).Error)
	require.Equal(t, "failed", run("changed", "coding-vip/x").Status)
	require.NoError(t, db.First(&ch, ch.Id).Error)
	require.Equal(t, "new", ch.Models)
	require.Equal(t, "mock", ch.Key)
	var original model.Channel
	require.NoError(t, db.First(&original, manual.Id).Error)
	require.Equal(t, "manual", original.Key)
	require.Equal(t, "default", original.Group)
	require.Equal(t, 4, refreshed)
}

type supplyTransport func(*http.Request) (*http.Response, error)

func (f supplyTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func TestSupplyGroups(t *testing.T) {
	const overview = `{"keys":[{"id":"a","enabled":true,"purpose":"lab","tier":"vip","models":["org/x"]},{"id":"b","enabled":true,"purpose":"coding","tier":"official","models":["x","y"]}],"monitoring":[{"key_id":"a","blocked":null},{"key_id":"b","blocked":null}],"alerts":[{"key_id":"b","code":"quarantined"}]}`
	require.Equal(t, []string{"lab/org/x"}, supplyGroups(strings.NewReader(overview), 1))
	require.Nil(t, supplyGroups(strings.NewReader(overview), 2))
	require.Empty(t, supplyGroups(strings.NewReader(overview), 0))
	require.Equal(t, []string{"coding-official/x"}, supplyGroups(strings.NewReader(`{"published_groups":["coding-official/x"]}`), 2))
}

func TestSupplyInvalidOverview(t *testing.T) {
	old := supplyClient
	defer func() { supplyClient = old }()
	calls := 0
	body := ""
	supplyClient = &http.Client{Transport: supplyTransport(func(r *http.Request) (*http.Response, error) {
		calls++
		require.Equal(t, "GET", r.Method)
		require.Equal(t, "http://supply-controller:8088/api/overview", r.URL.String())
		require.Equal(t, "Bearer mock", r.Header.Get("Authorization"))
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body))}, nil
	})}
	require.Equal(t, "skipped", syncSupply(context.Background(), "mock", " ", []byte("1")).Status)
	require.Zero(t, calls)
	for _, body = range []string{`{}`, `{"published_groups":null}`, `{"published_groups":[]}`, `{"published_groups":["lab/x","lab/y"]}`, `{} {}`} {
		require.Equal(t, "failed", syncSupply(context.Background(), "mock", "fake", []byte("1")).Status)
	}
}
