// SPDX-License-Identifier: AGPL-3.0-or-later
import { useRef, useState } from 'react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { copyToClipboard } from '@/lib/copy-to-clipboard'
import { Button } from '@/components/ui/button'
import { useAuthStore } from '@/stores/auth-store'
import { publicSite } from '@/lib/site-mode'

export function TrialPack() {
  const root = useAuthStore(s => s.auth.user?.role === 100)
  const dialog = useRef<HTMLDialogElement>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  if (!root || publicSite) return null
  return <>
    <Button size='sm' variant='outline' onClick={() => dialog.current?.showModal()}>生成四组试用包</Button>
    <dialog ref={dialog} className='bg-background text-foreground m-auto w-[min(94vw,580px)] rounded-xl border p-5 backdrop:bg-black/40'
      onCancel={e => { if (busy) e.preventDefault() }} onClose={() => { setText(''); setError('') }}>
      <h2 className='mb-3 font-semibold'>DemoGateway · 四组试用包</h2>
      {!text ? <form className='grid gap-3' onSubmit={async e => {
        e.preventDefault()
        if (busy) return
        const form = new FormData(e.currentTarget)
        setBusy(true); setError('')
        try {
          const {data} = await api.post('/api/admin/supply/trial-pack', {dollars:Number(form.get('dollars')), days:Number(form.get('days'))})
          if (!data.success) {setError(data.message);return}
          const items: {name:string; key:string; pool:string}[] = data.items
          const labels = ['Provider A','Provider B','Provider C','Provider D']
          const expiry = new Date(data.expires*1000).toISOString().slice(0,19).replace('T',' ')
          setText(['接口地址：https://api.gateway.example/v1','','Key',...items.map(x=>`${x.name}：${x.key}`),'',`测试额度：每把 $${data.dollars}`,`有效期至：${expiry} UTC`,'','资源分组：',...items.map((x,i)=>`${x.name}    ${labels[i]}（${x.pool}/）`),'','使用对应 Key 请求 GET /v1/models，调用时保留模型前缀。'].join('\n'))
        } catch {setError('未收到创建结果，请先刷新令牌列表确认，避免重复生成。')}
        finally {setBusy(false)}
      }}>
        <label>每把额度（美元） <input className='w-24 rounded border p-1' required type='number' name='dollars' min='1' max='100' defaultValue='10'/></label>
        <label>有效期（天） <input className='w-24 rounded border p-1' required type='number' name='days' min='1' max='30' defaultValue='7'/></label>
        <p className='text-muted-foreground text-sm'>一次生成四把独立限额令牌，使用当前账户余额，不额外充值或冻结余额。Delta 排除 Haiku 5.5。</p>
        {error && <p role='alert'>{error}</p>}
        <Button type='submit' disabled={busy}>生成四把试用令牌</Button>
      </form> : <>
        <p>包含四把完整令牌，请仅私发给指定测试人。</p>
        <textarea className='my-3 w-full rounded border p-2 text-sm' rows={16} readOnly value={text} aria-label='试用包文本'/>
        <Button onClick={async()=>{if(await copyToClipboard(text)) toast.success('已复制四组试用信息');else toast.error('请手动复制文本')}}>复制全部测试信息</Button>
      </>}
      <Button className='mt-3' variant='outline' disabled={busy} onClick={()=>{dialog.current?.close(); if(text) window.location.reload()}}>关闭</Button>
    </dialog>
  </>
}
