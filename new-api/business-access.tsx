// SPDX-License-Identifier: AGPL-3.0-or-later
import { useTranslation } from 'react-i18next'

const profiles = ['', 'default', 'distill', 'biz-cd', 'lab-exp', 'biz-cl', 'biz-dl', 'biz-cdl']
const options = ['default', 'distill', 'lab-exp']

export function BusinessAccess({ groups, value, onChange }: {
  groups: string[]
  value?: string
  onChange: (value: string) => void
}) {
  const { i18n } = useTranslation()
  const zh = i18n.language.startsWith('zh')
  const mask = profiles.indexOf(value ?? '')
  if (!groups.includes('distill') || !groups.includes('default')) return null
  const labels = zh ? ['Coding 普通调用', 'Distill 蒸馏调用', 'Lab 实验线路'] : ['Coding', 'Distillation', 'Lab']
  return (
    <fieldset className='space-y-2 rounded-lg border p-3'>
      <legend className='px-1 text-sm font-medium'>{zh ? '允许使用的业务类型' : 'Allowed services'}</legend>
      {options.map((name, index) => {
        const bit = 1 << index
        const checked = mask > 0 && (mask & bit) !== 0
        return (
          <label key={name} className='flex items-center gap-2 text-sm'>
            <input type='checkbox' checked={checked} disabled={mask === bit || (!groups.includes(name) && !checked)}
              onChange={() => onChange(profiles[Math.max(mask, 0) ^ bit])} />
            {labels[index]} <code className='text-muted-foreground text-xs'>{name}</code>
          </label>
        )
      })}
      <p className='text-muted-foreground text-xs'>{mask < 1
        ? (zh ? '勾选将替换当前自定义分组。' : 'Selecting a service replaces the custom group.')
        : (zh ? '至少保留一项。每把令牌选择一个分组，共用账号余额。取消授权后对应令牌不能再调用。' : 'Keep at least one. Keys share the balance but use one group each. Revoking a group blocks its keys.')}</p>
    </fieldset>
  )
}
