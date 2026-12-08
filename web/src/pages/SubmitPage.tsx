/**
 * P1 提单 `/submit`（ux §3-P1）。
 *
 * 三个刻意的取舍：
 * 1. **提交成功不跳页**：表单原地换成结果卡，卡片里点名"卡在哪、等谁"。
 *    投屏时每次跳转都会让观众丢失位置感。
 * 2. **演示参数默认折叠、默认全关**：`over_standard` / `has_duplicate` /
 *    `missing_documents` 是 N3 的**输入**（后端直接读），不是模型的判断。
 *    把它们摆成正常字段，等于"你自己告诉它超标"；藏起来又像在演。
 *    所以放进一个明确标注"仅用于构造 N3 场景"的折叠区：先说输入，再说判定。
 * 3. 工号锁定为当前身份（mono 只读），并且**本地校验先于请求**：有错聚焦第一个错字段。
 */

import { useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'

import { submitCase } from '../api/client'
import type { CaseDetail, SubmitRequest } from '../api/types'
import { centsToInput, cn, formatCents, toCents } from '../lib/format'
import { describeError, type ErrorInfo } from '../lib/errors'
import { nodeLabel } from '../lib/nodes'
import { useSession } from '../hooks/useSession'
import { Button, TextLink } from '../components/ui/Button'
import { Field, INPUT_CLASS } from '../components/ui/Field'
import { InlineNote } from '../components/ui/InlineNote'
import { FlowPage } from '../components/shell/AppShell'
import { SectionTitle } from '../components/ui/States'

/** 材料字典 meta 里没有（ux §10-缺口 6）→ 前端内置 4 个预设 + 手输追加 */
const MATERIAL_PRESETS = ['发票', '行程单', '住宿单', '审批单']

const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}( ~ \d{4}-\d{2}-\d{2})?$/

interface FormState {
  trip_task: string
  trip_location: string
  trip_time: string
  projects: string[]
  estimated: string
  amount: string
  materials: string[]
  note: string
  over_standard: boolean
  has_duplicate: boolean
  missing_documents: string[]
}

const EMPTY_FORM: FormState = {
  trip_task: '',
  trip_location: '',
  trip_time: '',
  projects: [],
  estimated: '',
  amount: '',
  materials: [],
  note: '',
  over_standard: false,
  has_duplicate: false,
  missing_documents: [],
}

type FieldKey = 'trip_task' | 'trip_location' | 'trip_time' | 'estimated' | 'amount'

const FIELD_LABEL: Record<FieldKey, string> = {
  trip_task: '出差事由',
  trip_location: '出差城市',
  trip_time: '出差时间',
  estimated: '预计支出',
  amount: '实际金额',
}

export function SubmitPage() {
  const navigate = useNavigate()
  const { identity, meta, requestIdentity } = useSession()
  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({})
  const [alert, setAlert] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<ErrorInfo | null>(null)
  const [result, setResult] = useState<CaseDetail | null>(null)
  const [showDemo, setShowDemo] = useState(false)
  const [materialDraft, setMaterialDraft] = useState('')

  const inputRefs = useRef<Partial<Record<FieldKey, HTMLInputElement | null>>>({})

  const projectOptions = meta?.projects ?? []
  const defaultProjects = useMemo(
    () => form.projects.length > 0 ? form.projects : projectOptions.slice(0, 1).map((item) => item.code),
    [form.projects, projectOptions],
  )

  const patch = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }))
    setErrors((prev) => {
      if (!(key in prev)) return prev
      const next = { ...prev }
      delete next[key as FieldKey]
      return next
    })
  }

  const reset = () => {
    setForm(EMPTY_FORM)
    setErrors({})
    setAlert(null)
    setSubmitError(null)
    setResult(null)
  }

  const validate = (): Partial<Record<FieldKey, string>> => {
    const next: Partial<Record<FieldKey, string>> = {}
    if (!form.trip_task.trim()) next.trip_task = '填一句这次出差做什么'
    if (!form.trip_location.trim()) next.trip_location = '填出差城市，可以是建议值以外的城市'
    if (!form.trip_time.trim()) next.trip_time = '写成 2026-12-01 这样，起止时间用 ~ 连起来'
    else if (!DATE_PATTERN.test(form.trip_time.trim())) next.trip_time = '写成 2026-12-01 这样，起止时间用 ~ 连起来'

    for (const key of ['estimated', 'amount'] as const) {
      const raw = form[key].trim()
      if (!raw) next[key] = `填${FIELD_LABEL[key]}，单位为元`
      else {
        const cents = toCents(raw)
        if (cents === null) next[key] = '金额只填数字，最多两位小数，例如 1280.00'
        else if (cents <= 0) next[key] = '金额要大于 0'
      }
    }
    return next
  }

  const onSubmit = async () => {
    if (!identity || !requestIdentity) {
      setAlert('先选一个演示身份再提交。')
      return
    }
    const nextErrors = validate()
    setErrors(nextErrors)
    const firstError = (Object.keys(FIELD_LABEL) as FieldKey[]).find((key) => nextErrors[key])
    if (firstError) {
      const count = Object.keys(nextErrors).length
      const names = (Object.keys(nextErrors) as FieldKey[]).map((key) => FIELD_LABEL[key]).join('、')
      setAlert(`还有 ${count} 项没填：${names}`)
      inputRefs.current[firstError]?.focus()
      return
    }

    setAlert(null)
    setSubmitError(null)
    setSubmitting(true)
    const body: SubmitRequest = {
      employee_id: identity.employee_id,
      trip_task: form.trip_task.trim(),
      trip_location: form.trip_location.trim(),
      trip_time: form.trip_time.trim(),
      estimated_cost_cents: toCents(form.estimated.trim()) ?? 0,
      amount_cents: toCents(form.amount.trim()) ?? 0,
      projects: defaultProjects,
      submitted_materials: form.materials,
      missing_documents: form.missing_documents,
      has_duplicate: form.has_duplicate,
      over_standard: form.over_standard,
      free_text_note: form.note.trim(),
    }
    try {
      const created = await submitCase(body, { identity: requestIdentity })
      setResult(created)
      setAlert(null)
    } catch (err) {
      setSubmitError(describeError(err, { myRoleName: identity.role_name }))
    } finally {
      setSubmitting(false)
    }
  }

  /* ── 结果卡：表单原地替换（不跳页） ── */
  if (result) {
    const pending = result.pending
    return (
      <FlowPage>
        <div className="max-w-[720px]">
          <h1 tabIndex={-1} className="text-title text-ink-primary">
            已提交 · <span className="mono">{result.case_id}</span>
          </h1>
          <div className="card mt-6 p-5">
            <SectionTitle aside={<span className="mono">{result.status}</span>}>这张单现在在</SectionTitle>
            {pending ? (
              <>
                <p className="text-subhead text-ink-primary mt-3">
                  <span className="mono">{pending.node}</span> {nodeLabel(pending.node)} · 等待 {pending.role}
                </p>
                <p className="text-caption text-ink-secondary mt-2">{pending.question}</p>
                <p className="text-caption text-ink-tertiary mt-2">
                  下一步由{pending.role}在待办箱处理；你可以在这张单的详情页看到完整的判定轨迹。
                </p>
              </>
            ) : (
              <p className="text-body text-ink-secondary mt-3">这张单已经走完，没有待人工作答的卡点。</p>
            )}
            <dl className="mt-4 grid grid-cols-3 gap-4 border-t border-line-subtle pt-4">
              <div>
                <dt className="text-micro font-normal text-ink-tertiary">估算</dt>
                <dd className="mono tnum text-subhead text-ink-primary">{formatCents(result.estimated_cost_cents)}</dd>
              </div>
              <div>
                <dt className="text-micro font-normal text-ink-tertiary">核算</dt>
                <dd className="mono tnum text-subhead text-ink-disabled">{formatCents(result.calculated_cents)}</dd>
              </div>
              <div>
                <dt className="text-micro font-normal text-ink-tertiary">批准</dt>
                <dd className="mono tnum text-subhead text-ink-disabled">{formatCents(result.approved_amount_cents)}</dd>
              </div>
            </dl>
          </div>

          <div className="mt-4 flex items-center gap-2">
            <Button variant="primary" onClick={() => navigate(`/cases/${result.case_id}?from=submit`)}>
              查看这张单
            </Button>
            <Button variant="secondary" onClick={reset}>再提一张</Button>
            <TextLink onClick={() => navigate('/cases')}>回我的单据</TextLink>
          </div>
        </div>
      </FlowPage>
    )
  }

  return (
    <FlowPage>
      <div className="flex items-baseline justify-between">
        <h1 tabIndex={-1} className="text-title text-ink-primary">提交报销单</h1>
        <div className="flex items-center gap-3">
          <span className="mono text-mono text-ink-tertiary">
            以 {identity ? `${identity.name} · ${identity.employee_id}` : '未选身份'} 提交
          </span>
          <TextLink onClick={() => navigate('/cases')}>回我的单据</TextLink>
        </div>
      </div>

      {alert ? (
        <div className="mt-4 max-w-[720px]">
          <InlineNote tone="danger" message={alert} assertive />
        </div>
      ) : null}
      {submitError ? (
        <div className="mt-4 max-w-[720px]">
          <InlineNote
            tone={submitError.tone}
            message={submitError.message}
            hint={submitError.hint}
            action={<TextLink onClick={() => setSubmitError(null)}>关闭</TextLink>}
            assertive
          />
        </div>
      ) : null}

      <form
        className="mt-6 max-w-[720px] space-y-4"
        aria-busy={submitting}
        onSubmit={(event) => {
          event.preventDefault()
          void onSubmit()
        }}
      >
        <Field label="出差事由" required error={errors.trip_task}>
          {({ inputId, describedBy }) => (
            <input
              id={inputId}
              ref={(node) => { inputRefs.current.trip_task = node }}
              aria-describedby={describedBy}
              aria-invalid={Boolean(errors.trip_task)}
              className={INPUT_CLASS}
              value={form.trip_task}
              readOnly={submitting}
              placeholder="例如：太原客户现场支持"
              onChange={(event) => patch('trip_task', event.target.value)}
            />
          )}
        </Field>

        <div className="grid grid-cols-2 gap-4">
          <Field label="出差城市" required error={errors.trip_location} hint="建议值可选，也可以手输">
            {({ inputId, describedBy }) => (
              <>
                <input
                  id={inputId}
                  ref={(node) => { inputRefs.current.trip_location = node }}
                  aria-describedby={describedBy}
                  aria-invalid={Boolean(errors.trip_location)}
                  className={INPUT_CLASS}
                  list="city-options"
                  value={form.trip_location}
                  readOnly={submitting}
                  placeholder="太原"
                  onChange={(event) => patch('trip_location', event.target.value)}
                />
                <datalist id="city-options">
                  {(meta?.cities ?? []).map((city) => (
                    <option key={city} value={city} />
                  ))}
                </datalist>
              </>
            )}
          </Field>

          <Field label="出差时间" required error={errors.trip_time} hint="起止用 ~ 连起来：2026-12-01 ~ 2026-12-03">
            {({ inputId, describedBy }) => (
              <input
                id={inputId}
                ref={(node) => { inputRefs.current.trip_time = node }}
                aria-describedby={describedBy}
                aria-invalid={Boolean(errors.trip_time)}
                className={INPUT_CLASS}
                value={form.trip_time}
                readOnly={submitting}
                placeholder="2026-12-01"
                onChange={(event) => patch('trip_time', event.target.value)}
              />
            )}
          </Field>
        </div>

        <div className="flex flex-col gap-1">
          <span className="text-micro text-ink-primary">承担项目</span>
          <div className="flex flex-wrap gap-2">
            {projectOptions.map((project) => {
              const selected = defaultProjects.includes(project.code)
              return (
                <button
                  key={project.code}
                  type="button"
                  aria-pressed={selected}
                  disabled={submitting}
                  onClick={() =>
                    patch(
                      'projects',
                      selected
                        ? defaultProjects.filter((code) => code !== project.code)
                        : [...defaultProjects, project.code],
                    )
                  }
                  className={cn(
                    'mono h-8 rounded-sm border px-2 text-mono',
                    selected ? 'border-accent bg-accent-wash text-accent' : 'border-line text-ink-secondary',
                  )}
                >
                  {project.code}
                </button>
              )
            })}
            <span className="mono self-center text-mono text-ink-tertiary">
              {defaultProjects.length === 0 ? '至少选一个项目' : `将提交：${defaultProjects.join('、')}`}
            </span>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
          <Field label="预计支出（元）" required error={errors.estimated}>
            {({ inputId, describedBy }) => (
              <input
                id={inputId}
                ref={(node) => { inputRefs.current.estimated = node }}
                aria-describedby={describedBy}
                aria-invalid={Boolean(errors.estimated)}
                className={cn(INPUT_CLASS, 'tnum text-right')}
                inputMode="decimal"
                value={form.estimated}
                readOnly={submitting}
                placeholder="1280.00"
                onBlur={() => {
                  const cents = toCents(form.estimated.trim())
                  if (cents !== null) patch('estimated', centsToInput(cents))
                }}
                onChange={(event) => patch('estimated', event.target.value)}
              />
            )}
          </Field>

          <Field label="实际金额（元）" required error={errors.amount}>
            {({ inputId, describedBy }) => (
              <input
                id={inputId}
                ref={(node) => { inputRefs.current.amount = node }}
                aria-describedby={describedBy}
                aria-invalid={Boolean(errors.amount)}
                className={cn(INPUT_CLASS, 'tnum text-right')}
                inputMode="decimal"
                value={form.amount}
                readOnly={submitting}
                placeholder="1280.00"
                onBlur={() => {
                  const cents = toCents(form.amount.trim())
                  if (cents !== null) patch('amount', centsToInput(cents))
                }}
                onChange={(event) => patch('amount', event.target.value)}
              />
            )}
          </Field>
        </div>

        <div className="flex flex-col gap-1">
          <span className="text-micro text-ink-primary">材料清单</span>
          <div className="flex flex-wrap items-center gap-2">
            {MATERIAL_PRESETS.map((item) => {
              const selected = form.materials.includes(item)
              return (
                <button
                  key={item}
                  type="button"
                  aria-pressed={selected}
                  disabled={submitting}
                  onClick={() =>
                    patch('materials', selected ? form.materials.filter((value) => value !== item) : [...form.materials, item])
                  }
                  className={cn(
                    'h-8 rounded-sm border px-2 text-caption',
                    selected ? 'border-accent bg-accent-wash text-accent' : 'border-line text-ink-secondary',
                  )}
                >
                  {item}
                </button>
              )
            })}
            <input
              className={cn(INPUT_CLASS, 'h-8 w-[160px] py-0')}
              value={materialDraft}
              readOnly={submitting}
              placeholder="其他材料，回车追加"
              onChange={(event) => setMaterialDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key !== 'Enter') return
                event.preventDefault()
                const text = materialDraft.trim()
                if (!text) return
                patch('materials', [...form.materials, text])
                setMaterialDraft('')
              }}
            />
          </div>
        </div>

        <Field label="备注">
          {({ inputId }) => (
            <textarea
              id={inputId}
              className={cn(INPUT_CLASS, 'min-h-[72px]')}
              value={form.note}
              readOnly={submitting}
              placeholder="可以写一句说明，会进入审批时间线"
              onChange={(event) => patch('note', event.target.value)}
            />
          )}
        </Field>

        {/* 演示参数：先说输入，再说判定 */}
        <div className="rounded-md border border-line-subtle bg-surface-2">
          <button
            type="button"
            aria-expanded={showDemo}
            onClick={() => setShowDemo((value) => !value)}
            className="flex h-9 w-full items-center gap-2 px-3 text-left"
          >
            <span className="mono text-mono text-ink-tertiary">演示参数（仅用于构造 N3 场景）</span>
            <span aria-hidden="true" className="ml-auto text-ink-tertiary">{showDemo ? '▴' : '▾'}</span>
          </button>
          {showDemo ? (
            <div className="space-y-3 border-t border-line-subtle px-3 py-3">
              <p className="text-mono mono text-ink-tertiary">
                这三项是 N3 的**输入**，不是模型的判断。勾了再说"我们把这笔单据设成超标，看它怎么判"，故事才站得住。
              </p>
              <label className="flex items-center gap-2 text-caption text-ink-secondary">
                <input
                  type="checkbox"
                  checked={form.over_standard}
                  disabled={submitting}
                  onChange={(event) => patch('over_standard', event.target.checked)}
                />
                金额超标（over_standard）
              </label>
              <label className="flex items-center gap-2 text-caption text-ink-secondary">
                <input
                  type="checkbox"
                  checked={form.has_duplicate}
                  disabled={submitting}
                  onChange={(event) => patch('has_duplicate', event.target.checked)}
                />
                有重复票据（has_duplicate）
              </label>
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-caption text-ink-secondary">缺件（missing_documents）</span>
                {MATERIAL_PRESETS.map((item) => {
                  const selected = form.missing_documents.includes(item)
                  return (
                    <button
                      key={item}
                      type="button"
                      aria-pressed={selected}
                      disabled={submitting}
                      onClick={() =>
                        patch(
                          'missing_documents',
                          selected ? form.missing_documents.filter((value) => value !== item) : [...form.missing_documents, item],
                        )
                      }
                      className={cn(
                        'h-7 rounded-sm border px-2 text-mono mono',
                        selected ? 'border-feedback-warning bg-feedback-warn-bg text-risk-mid-fg' : 'border-line text-ink-secondary',
                      )}
                    >
                      {item}
                    </button>
                  )
                })}
              </div>
            </div>
          ) : null}
        </div>

        <div className="flex items-center gap-2 border-t border-line-subtle pt-4">
          <Button variant="primary" type="submit" disabled={submitting || !identity}>
            {submitting ? '提交中…' : '提交'}
          </Button>
          <Button variant="secondary" onClick={() => navigate('/cases')} disabled={submitting}>
            取消
          </Button>
          {submitting ? <span className="mono text-mono text-ink-tertiary">submitting</span> : null}
        </div>
      </form>
    </FlowPage>
  )
}
