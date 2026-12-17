// SPDX-License-Identifier: AGPL-3.0-or-later
package router

import (
	"errors"
	"github.com/QuantumNous/new-api/common"
	"github.com/QuantumNous/new-api/model"
	"github.com/QuantumNous/new-api/service"
	"github.com/QuantumNous/new-api/setting/operation_setting"
	"github.com/gin-gonic/gin"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
	"gorm.io/gorm/logger"
	"net/http"
	"strings"
)

// Called only inside the root-only session-authenticated supply workspace.
func createTrialPack(c *gin.Context) {
	var input struct {
		Dollars int `json:"dollars"`
		Days    int `json:"days"`
	}
	if c.ContentType() != "application/json" || c.ShouldBindJSON(&input) != nil || input.Dollars < 1 || input.Dollars > 100 || input.Days < 1 || input.Days > 30 {
		c.JSON(http.StatusBadRequest, gin.H{"success": false})
		return
	}
	uid := c.GetInt("id")
	now := common.GetTimestamp()
	expires := now + int64(input.Days)*86400
	quota, err := common.QuotaFromFloatStrict(float64(input.Dollars) * common.QuotaPerUnit)
	if err != nil || quota <= 0 {
		c.AbortWithStatus(400)
		return
	}
	groups := []struct{ name, pool, group string }{
		{"Provider-A", "coding-alpha", "default"}, {"Provider-B", "coding-beta", "default"},
		{"Provider-C", "distill-gamma", "distill"}, {"Provider-D", "coding-delta", "default"},
	}
	result := []gin.H{}
	reason := "创建失败，未发放令牌"
	err = model.DB.WithContext(c.Request.Context()).Session(&gorm.Session{Logger: logger.Discard}).Transaction(func(tx *gorm.DB) error {
		var user model.User
		if err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).Select("id", "group", "quota", "status").First(&user, uid).Error; err != nil {
			return err
		}
		if user.Status != common.UserStatusEnabled || user.Quota/4 < quota {
			reason = "当前账户可用余额不足四把令牌总额度"
			return errors.New("balance")
		}
		usable := service.GetUserUsableGroups(user.Group)
		var count int64
		if err := tx.Model(&model.Token{}).Where("user_id = ?", uid).Count(&count).Error; err != nil {
			return err
		}
		if int(count)+4 > operation_setting.GetMaxUserTokens() {
			reason = "令牌数量上限不足"
			return errors.New("limit")
		}
		var recent int64
		if err := tx.Model(&model.Token{}).Where("user_id = ? AND name LIKE ? AND created_time >= ?", uid, "TrialPack-%", now-30).Count(&recent).Error; err != nil {
			return err
		}
		if recent > 0 {
			reason = "刚已生成试用包，请检查令牌列表"
			return errors.New("duplicate")
		}
		for _, g := range groups {
			if _, ok := usable[g.group]; !ok {
				reason = "当前账户需要同时具备 Coding 和蒸馏权限"
				return errors.New("group")
			}
			var models []string
			err := tx.Model(&model.Ability{}).Where(&model.Ability{Group: g.group, Enabled: true}).Where("model LIKE ? AND model <> ?", g.pool+"/claude-%", "coding-delta/claude-haiku-5-5").Distinct().Order("model").Pluck("model", &models).Error
			if err != nil {
				return err
			}
			if len(models) == 0 {
				reason = g.name + " 没有已启用的模型"
				return errors.New("models")
			}
			key, err := common.GenerateKey()
			if err != nil {
				return err
			}
			token := model.Token{UserId: uid, Name: "TrialPack-" + g.pool, Key: key, CreatedTime: now, AccessedTime: now, ExpiredTime: expires, RemainQuota: quota, ModelLimitsEnabled: true, ModelLimits: strings.Join(models, ","), Group: g.group}
			if err := tx.Create(&token).Error; err != nil {
				return err
			}
			if err := tx.Model(&token).Update("allow_user_quota_query", false).Error; err != nil {
				return err
			}
			result = append(result, gin.H{"name": g.name, "key": "sk-" + key, "pool": g.pool})
		}
		return nil
	})
	if err != nil {
		c.JSON(200, gin.H{"success": false, "message": reason})
		return
	}
	c.JSON(200, gin.H{"success": true, "items": result, "expires": expires, "dollars": input.Dollars})
}
