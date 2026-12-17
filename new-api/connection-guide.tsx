// SPDX-License-Identifier: AGPL-3.0-or-later
import { useQuery } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { CopyButton } from '@/components/copy-button'
import { Button } from '@/components/ui/button'
import { useStatus } from '@/hooks/use-status'
import { getUserModels } from '@/lib/api'
import { requireServerSuccess } from '@/lib/server-error-message'
import { useAuthStore } from '@/stores/auth-store'

export function ConnectionGuide() {
  const { i18n } = useTranslation()
  const zh = i18n.language.startsWith('zh')
  const { status } = useStatus()
  const userId = useAuthStore((state) => state.auth.user?.id)
  const [filter, setFilter] = useState('')
  const query = useQuery({
    queryKey: ['connection-models', userId],
    queryFn: async () => requireServerSuccess(await getUserModels()),
    enabled: !!userId,
    retry: false,
  })
  const configured = status?.server_address?.trim().replace(/\/+$/, '').replace(/\/v1$/, '')
  const root = !configured || configured === 'http://localhost:3000'
    ? window.location.origin : configured
  const models = [...new Set(query.data?.data ?? [])].sort()
  const matches = models.filter(m => m.toLowerCase().includes(filter.trim().toLowerCase()))
  const copy = (value: string) => <CopyButton value={value} size='sm'
    tooltip={zh ? '复制' : 'Copy'} aria-label={`${zh ? '复制' : 'Copy'} ${value}`} />
  return (
    <section className='bg-card max-h-[45%] shrink-0 overflow-y-auto rounded-xl border p-3 text-sm'>
      <div className='grid min-w-0 gap-2 lg:grid-cols-3'>
        {[
          ['OpenAI SDK · Base URL', `${root}/v1`, 'POST /v1/chat/completions'],
          ['Anthropic SDK · Base URL', root, 'POST /v1/messages'],
          [zh ? '令牌可用模型 · GET' : 'Token models · GET', `${root}/v1/models`, 'Authorization: Bearer <API_KEY>'],
        ].map(([label, url, hint]) => (
          <div key={url} className='bg-muted/40 hover:border-primary/40 min-w-0 rounded-lg border px-3 py-2 transition-colors'>
            <div className='flex items-center justify-between gap-1'>
              <strong className='text-xs font-medium'>{label}</strong>{copy(url)}
            </div>
            <code className='block break-all select-text'>{url}</code>
            <span className='text-muted-foreground mt-1 hidden font-mono text-xs break-all lg:block'>{hint}</span>
          </div>
        ))}
      </div>
      <div className='mt-2 flex flex-wrap items-center gap-2'>
        <strong>{zh ? '账号可用模型' : 'Account models'}{query.isSuccess && ` (${models.length})`}</strong>
        <Button type='button' size='sm' variant='ghost' disabled={query.isFetching} onClick={() => query.refetch()}>
          <RefreshCw className={query.isFetching ? 'animate-spin' : ''}/>{zh ? '刷新' : 'Refresh'}
        </Button>
        {models.length > 6 && <input type='search' className='rounded-md border px-2 py-1' placeholder={zh ? '搜索模型 ID' : 'Filter models'} value={filter} onChange={e => setFilter(e.target.value)} />}
        <span className='text-muted-foreground text-xs'>{zh ? '令牌分组和白名单可能进一步限制可用模型，以 GET /v1/models 为准。' : 'Token groups and allowlists may restrict access. Check GET /v1/models.'}</span>
      </div>
      <div className='mt-1 flex flex-wrap items-center gap-2'>
        {query.isPending ? (zh ? '正在加载模型…' : 'Loading models…') : query.isError ? (zh ? '模型加载失败，请刷新。' : 'Failed to load models. Refresh to retry.') : !models.length ? (zh ? '当前账号暂无可用模型，请联系管理员开通分组。' : 'No models available. Ask an administrator for group access.') : !matches.length ? (zh ? '没有匹配的模型' : 'No matches') : matches.map(m => (
          <span key={m} className='flex max-w-full items-center rounded-md border ps-2'><code className='select-text break-all text-xs'>{m}</code>{copy(m)}</span>
        ))}
      </div>
    </section>
  )
}
