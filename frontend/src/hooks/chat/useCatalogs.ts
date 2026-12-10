import { useEffect, useState } from 'react'
import type { ExpertCatalogItem } from '../../components/chat/PluginSelector'
import type { SkillCatalogItem } from '../../components/chat/SkillSelector'
import { apiUrl } from '../../lib/system-adapter'

/**
 * 专家目录加载（GET /api/experts），供选择器 UI 使用。
 * 无 store 依赖，仅由参数驱动；enabled=false 或无 token 时保持空列表、不发起请求。
 *
 * 注意与 useExpertsCatalog（复数）区分：本 hook 返回完整目录项数组 + loading，供选择器 UI 用；
 * useExpertsCatalog 只返回专家 id 的可用性判断（模块级缓存），不返回目录列表。
 */
export function useExpertCatalog(enabled: boolean, token: string | null): {
  experts: ExpertCatalogItem[]
  loading: boolean
} {
  const [experts, setExperts] = useState<ExpertCatalogItem[]>([])
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!enabled || !token) return
    let cancelled = false
    setLoading(true)
    void (async () => {
      try {
        const res = await fetch(apiUrl('/api/experts'), { headers: { Authorization: `Bearer ${token}` } })
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const data = await res.json() as ExpertCatalogItem[]
        if (!cancelled) setExperts(Array.isArray(data) ? data : [])
      } catch {
        if (!cancelled) setExperts([])
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
  }, [enabled, token])

  return { experts, loading }
}

/**
 * 技能目录加载（GET /api/skills）并展平为按技能为单位的列表，
 * 供技能面板与 `/` 触发菜单共用。无 store 依赖，仅由参数驱动；
 * enabled=false 或无 token 时保持空列表、不发起请求。
 */
export function useSkillCatalog(enabled: boolean, token: string | null): {
  skills: SkillCatalogItem[]
  loading: boolean
  loaded: boolean
} {
  const [skills, setSkills] = useState<SkillCatalogItem[]>([])
  const [loading, setLoading] = useState(false)
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    if (!enabled || !token) return
    let cancelled = false
    setLoading(true)
    setLoaded(false)
    void (async () => {
      try {
        const res = await fetch(apiUrl('/api/skills'), { headers: { Authorization: `Bearer ${token}` } })
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const packages = await res.json() as Array<{
          expert_name: string
          skills: Array<{ id: string; name: string; name_zh?: string | null; description?: string }>
        }>
        if (!cancelled) {
          setSkills(packages.flatMap((pkg) => pkg.skills.map((skill) => ({
            id: skill.id,
            name: skill.name,
            nameZh: skill.name_zh ?? null,
            description: skill.description ?? '',
            pluginName: pkg.expert_name,
          }))))
          setLoaded(true)
        }
      } catch {
        if (!cancelled) {
          setSkills([])
          setLoaded(false)
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
  }, [enabled, token])

  return { skills, loading, loaded }
}
