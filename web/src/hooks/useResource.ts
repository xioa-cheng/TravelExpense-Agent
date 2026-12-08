/**
 * 数据获取的唯一 Hook。
 *
 * 加载规则照 ux §4.1：
 * - **首次加载**（该区块没有任何历史数据）→ `正在读取…`，且延迟 400ms 才出现，
 *   避免快请求闪一下白字。不用骨架屏（视觉 §8：骨架屏超过 1 帧即违规）。
 * - **刷新**（已有数据）→ 什么都不显示，旧数据继续在，新数据到达后原地替换
 *   （stale-while-revalidate）。超过 1.5s 未回才在区块右上出现 `刷新中`。
 * - **key 变化**（切身份 / 换单据）→ **立刻清空**。旧身份的数据在新身份下多留
 *   200ms，观众就会看到"员工能看到全部单据"的假象。
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import { ApiError } from '../api/client'

export interface Resource<T> {
  data: T | null
  error: ApiError | null
  /** 首次加载中（data 为空且有请求在飞） */
  loading: boolean
  /** 有旧数据时的静默刷新中 */
  revalidating: boolean
  /** 静默刷新超过 1.5s：界面可以显示 `刷新中` */
  slowRevalidate: boolean
  refresh: () => void
  /** 原地替换数据（作答成功后更新详情，不用整页重取） */
  setData: (updater: T | ((prev: T | null) => T | null)) => void
  /** 写入一个行内错误（409/403 家族由作答动作写入，不走 useResource 的请求错误） */
  setError: (error: ApiError | null) => void
}

interface InternalState<T> {
  data: T | null
  error: ApiError | null
  pending: boolean
}

const EMPTY: InternalState<never> = { data: null, error: null, pending: false }

export function useResource<T>(
  key: string | null,
  load: ((signal: AbortSignal) => Promise<T>) | null,
  options: { enabled?: boolean } = {},
): Resource<T> {
  const enabled = options.enabled ?? true
  const [state, setState] = useState<InternalState<T>>(EMPTY as InternalState<T>)
  const [nonce, setNonce] = useState(0)
  const [slowRevalidate, setSlowRevalidate] = useState(false)

  // load 每次渲染都是新函数，不能进依赖数组，否则无限重取
  const loadRef = useRef(load)
  loadRef.current = load
  const keyRef = useRef<string | null>(null)

  useEffect(() => {
    if (!key || !enabled) {
      setState(EMPTY as InternalState<T>)
      keyRef.current = key
      return
    }
    const keyChanged = keyRef.current !== key
    keyRef.current = key

    const controller = new AbortController()
    let alive = true
    setState((prev) =>
      keyChanged ? { data: null, error: null, pending: true } : { ...prev, error: null, pending: true },
    )

    const loader = loadRef.current
    if (!loader) {
      setState(EMPTY as InternalState<T>)
      return
    }

    loader(controller.signal)
      .then((data) => {
        if (!alive || controller.signal.aborted) return
        setState({ data, error: null, pending: false })
      })
      .catch((err: unknown) => {
        if (!alive || controller.signal.aborted) return
        // 取消不是错误
        if (err instanceof DOMException && err.name === 'AbortError') return
        const apiError = err instanceof ApiError ? err : new ApiError(0, 'network_error', String(err))
        setState((prev) => ({ ...prev, error: apiError, pending: false }))
      })

    return () => {
      alive = false
      controller.abort()
    }
  }, [key, enabled, nonce])

  // `刷新中` 只在"有旧数据 + 超过 1.5s"时出现
  useEffect(() => {
    if (!state.pending || state.data === null) {
      setSlowRevalidate(false)
      return
    }
    const timer = window.setTimeout(() => setSlowRevalidate(true), 1500)
    return () => window.clearTimeout(timer)
  }, [state.pending, state.data])

  const refresh = useCallback(() => setNonce((value) => value + 1), [])

  const setData = useCallback((updater: T | ((prev: T | null) => T | null)) => {
    setState((prev) => ({
      ...prev,
      data:
        typeof updater === 'function'
          ? (updater as (prev: T | null) => T | null)(prev.data)
          : updater,
    }))
  }, [])

  const setError = useCallback((error: ApiError | null) => {
    setState((prev) => ({ ...prev, error }))
  }, [])

  return {
    data: state.data,
    error: state.error,
    loading: state.pending && state.data === null,
    revalidating: state.pending && state.data !== null,
    slowRevalidate,
    refresh,
    setData,
    setError,
  }
}

/**
 * 延迟标志：`正在读取…` 要等 400ms 才出现（ux §4.1）。
 * 返回 true 表示"已经过了 delay 且仍处于 active"。
 */
export function useDelayedFlag(active: boolean, delay = 400): boolean {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    if (!active) {
      setReady(false)
      return
    }
    const timer = window.setTimeout(() => setReady(true), delay)
    return () => window.clearTimeout(timer)
  }, [active, delay])
  return ready
}
