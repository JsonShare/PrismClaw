/**
 * 交接时带哪套专家 / 技能。
 *
 * 取值来自真实专家目录（`backend/.prismclaw/experts/translation-med`），
 * 不是交接契约里的占位名——占位名在目录里不存在，传给核心会变成
 * 「选了专家但目录里没有」。
 */
export const MEDICAL_TRANSLATION_EXPERT_ID = 'translation-med'

// 跨组件传递的技能 id 一律用 qualified id（owner:name）：`/api/skills` 返回的就是
// 这个形态，ChatPage 的过滤、ChatInputBox 的 selected_skill_ids、正文 <|skill|...|>
// marker、后端 resolve_designated_in_scope 都按它工作。裸名只存在于专家包内部
// frontmatter / allowlist，传出去会被前端清单过滤成 []。
export const MEDICAL_TRANSLATION_SKILL = 'translation-med:medical-translation'

/** 智能病历页的专家与技能（`backend/.prismclaw/experts/record-med`） */
export const RECORD_EXPERT_ID = 'record-med'
export const RECORD_SKILL = 'record-med:panoramic-record-html'
