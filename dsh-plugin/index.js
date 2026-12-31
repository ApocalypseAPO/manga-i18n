import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const SKILL_DIR = fileURLToPath(new URL('./skills/manga-i18n/', import.meta.url))
const SKILL_FILE = fileURLToPath(new URL('./skills/manga-i18n/SKILL.md', import.meta.url))
const PROVIDER = 'manga-i18n'
const BUNDLED_RANK = 600
const INVOCATION = Object.freeze({ modelInvocable: true, userInvocable: true })

function parseSkillFile(text) {
  const source = text.replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n')
  const lines = source.split('\n')
  if (lines[0] !== '---') throw new Error('Manga I18n skill: missing YAML frontmatter')
  const close = lines.indexOf('---', 1)
  if (close < 0) throw new Error('Manga I18n skill: unclosed YAML frontmatter')
  const field = (key) => {
    const line = lines.slice(1, close).find(item => item.startsWith(`${key}:`))
    if (line === undefined) return undefined
    let value = line.slice(key.length + 1).trim()
    const quoted = value.length >= 2
      && ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'")))
    if (quoted) value = value.slice(1, -1)
    return value.length > 0 ? value : undefined
  }
  const name = field('name')
  const description = field('description')
  if (name === undefined || description === undefined) {
    throw new Error('Manga I18n skill: frontmatter requires name and description')
  }
  if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(name)) {
    throw new Error(`Manga I18n skill: invalid skill name "${name}"`)
  }
  return { name, description, body: lines.slice(close + 1).join('\n').trim() }
}

async function loadSkill() {
  return parseSkillFile(await readFile(SKILL_FILE, 'utf8'))
}

function summary(skill) {
  return {
    name: skill.name,
    description: skill.description,
    invocation: INVOCATION,
    provider: PROVIDER,
    source: 'bundled',
    rank: BUNDLED_RANK,
    locator: SKILL_FILE,
    path: SKILL_FILE,
    resourceBase: { kind: 'directory', path: SKILL_DIR },
  }
}

const provider = {
  name: PROVIDER,
  async list() {
    return [summary(await loadSkill())]
  },
  async get(candidate) {
    const skill = await loadSkill()
    if (candidate.name !== skill.name) return undefined
    return {
      name: skill.name,
      description: skill.description,
      invocation: INVOCATION,
      provider: PROVIDER,
      source: 'bundled',
      path: SKILL_FILE,
      resourceBase: { kind: 'directory', path: SKILL_DIR },
      content: skill.body,
    }
  },
}

export const name = 'manga-i18n-dsh'
export const inject = ['skills']

export function apply(ctx) {
  ctx.skills.registerProvider(() => provider)
}
