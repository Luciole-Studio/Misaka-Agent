import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { dirname, extname, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const DEFAULT_ROOT = 'apps/web/src'
const DEFAULT_DICTIONARY = 'apps/web/src/translations.ts'
const DEFAULT_ALLOWLIST = 'scripts/i18n-allowlist.json'
const DEFAULT_REPORT = 'reports/i18n.json'
const EXAMPLE_FILE = 'apps/web/src/examples.ts'
const HAN = /\p{Script=Han}/u
const CATEGORIES = ['covered', 'needs-translation', 'non-ui', 'manual-review']
const VISIBLE_ATTRIBUTES = new Set([
  'alt',
  'aria-description',
  'aria-label',
  'aria-placeholder',
  'aria-roledescription',
  'aria-valuetext',
  'closelabel',
  'confirmlabel',
  'description',
  'emptytext',
  'errortext',
  'helpertext',
  'hint',
  'label',
  'loadingtext',
  'message',
  'placeholder',
  'successtext',
  'text',
  'title',
  'tooltip',
])
const UI_SINKS = new Set([
  'alert',
  'confirm',
  'notice',
  'prompt',
  'report',
  'say',
  'setError',
  'setMessage',
  'setNotice',
  'setProblem',
  'setStatus',
  'setToast',
  'showError',
  'showMessage',
  'showNotice',
  'warn',
])

function usage() {
  return `Usage: node scripts/check-i18n.mjs [--report [path]] [--check] [options]

Options:
  --report [path]       Write deterministic JSON and Markdown reports (default: ${DEFAULT_REPORT}).
  --check               Exit 1 when needs-translation or unresolved manual-review candidates exist.
  --root <path>         TSX source root (default: ${DEFAULT_ROOT}).
  --dictionary <path>   translations.ts dictionary (default: ${DEFAULT_DICTIONARY}).
  --allowlist <path>    Exact file/text allowlist with reasons (default: ${DEFAULT_ALLOWLIST}).
  --help                Show this help.

--report never fails because of untranslated UI. --check is intended for a later
translation batch; CI currently runs report mode only.`
}

function parseArgs(argv) {
  const options = {
    root: DEFAULT_ROOT,
    dictionary: DEFAULT_DICTIONARY,
    allowlist: DEFAULT_ALLOWLIST,
    report: undefined,
    check: false,
    help: false,
  }
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]
    if (arg === '--report') {
      const next = argv[i + 1]
      if (next && !next.startsWith('--')) {
        options.report = next
        i++
      } else options.report = DEFAULT_REPORT
    } else if (arg === '--check') options.check = true
    else if (arg === '--root') options.root = requireValue(argv, ++i, arg)
    else if (arg === '--dictionary') options.dictionary = requireValue(argv, ++i, arg)
    else if (arg === '--allowlist') options.allowlist = requireValue(argv, ++i, arg)
    else if (arg === '--help' || arg === '-h') options.help = true
    else throw Error(`Unknown argument: ${arg}`)
  }
  return options
}

function requireValue(argv, index, flag) {
  const value = argv[index]
  if (!value || value.startsWith('--')) throw Error(`Missing value for ${flag}`)
  return value
}

function posix(path) {
  return path.split(sep).join('/')
}

function fromCwd(cwd, path) {
  return resolve(cwd, path)
}

function projectPath(path, cwd = process.cwd()) {
  return posix(relative(cwd, fromCwd(cwd, path)))
}

function normalizeText(text) {
  return text.replace(/\s+/g, ' ').trim()
}

function compareText(a, b) {
  return a < b ? -1 : a > b ? 1 : 0
}

function hasHan(text) {
  return HAN.test(text)
}

function listSourceFiles(root, cwd = process.cwd()) {
  const files = []
  function walk(directory) {
    for (const entry of readdirSync(directory, { withFileTypes: true }).sort((a, b) =>
      compareText(a.name, b.name),
    )) {
      const path = resolve(directory, entry.name)
      if (entry.isDirectory()) walk(path)
      else if (entry.isFile() && (extname(path) === '.ts' || extname(path) === '.tsx')) files.push(path)
    }
  }
  walk(fromCwd(cwd, root))
  return files
}

function exclusionReason(file) {
  const parts = file.split('/')
  const base = parts.at(-1)
  if (file === EXAMPLE_FILE) return '示例材料与示例原文，不作为界面翻译候选'
  if (
    base.endsWith('.test.ts') ||
    base.endsWith('.test.tsx') ||
    base.endsWith('.spec.ts') ||
    base.endsWith('.spec.tsx')
  )
    return '测试文件'
  if (parts.includes('__tests__') || parts.includes('__fixtures__')) return '测试夹具目录'
  if (base.includes('.fixture.') || base.includes('.stories.')) return '测试夹具或示例故事'
  return undefined
}

function parseSource(file, text) {
  return ts.createSourceFile(
    file,
    text,
    ts.ScriptTarget.Latest,
    true,
    file.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  )
}

export function readDictionary(path, cwd = process.cwd()) {
  const file = projectPath(path, cwd)
  const source = parseSource(file, readFileSync(fromCwd(cwd, path), 'utf8'))
  const keys = []
  const incomplete = []
  let found = false
  function visit(node) {
    if (
      ts.isVariableDeclaration(node) &&
      ts.isIdentifier(node.name) &&
      node.name.text === 'dictionary' &&
      node.initializer &&
      ts.isObjectLiteralExpression(node.initializer)
    ) {
      found = true
      for (const property of node.initializer.properties) {
        if (!ts.isPropertyAssignment(property)) continue
        const name = property.name
        if (ts.isStringLiteral(name) || ts.isIdentifier(name)) {
          keys.push(name.text)
          if (!isCompleteEntry(property.initializer)) incomplete.push(name.text)
        }
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(source)
  if (!found) throw Error(`Dictionary export not found in ${file}`)
  const duplicates = keys.filter((key, index) => keys.indexOf(key) !== index)
  if (duplicates.length)
    throw Error(`Duplicate dictionary keys in ${file}: ${[...new Set(duplicates)].join(', ')}`)
  return { file, keys: [...new Set(keys)].sort(compareText), incomplete: incomplete.sort(compareText) }
}

function isCompleteEntry(node) {
  if (!ts.isArrayLiteralExpression(node) || node.elements.length !== 2) return false
  return node.elements.every(
    (element) =>
      (ts.isStringLiteral(element) || ts.isNoSubstitutionTemplateLiteral(element)) &&
      element.text.trim().length > 0,
  )
}

export function loadAllowlist(path, cwd = process.cwd()) {
  const file = projectPath(path, cwd)
  const data = JSON.parse(readFileSync(fromCwd(cwd, path), 'utf8'))
  if (data.version !== 1 || !Array.isArray(data.entries)) throw Error(`Invalid allowlist schema in ${file}`)
  const allowed = new Set(['file', 'text', 'reason', 'category'])
  const entries = data.entries.map((entry, index) => {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) invalid(index, 'entry must be an object')
    for (const key of Object.keys(entry)) if (!allowed.has(key)) invalid(index, `unsupported key ${key}`)
    if (typeof entry.file !== 'string' || !entry.file.trim()) invalid(index, 'file is required')
    if (typeof entry.text !== 'string' || !entry.text.trim()) invalid(index, 'text is required')
    if (typeof entry.reason !== 'string' || !entry.reason.trim()) invalid(index, 'reason is required')
    if (entry.category !== 'non-ui' && entry.category !== 'manual-review')
      invalid(index, 'category must be non-ui or manual-review')
    const normalizedFile = posix(entry.file).replace(/^\.\//, '')
    if (
      normalizedFile.startsWith('/') ||
      normalizedFile.includes('\\') ||
      normalizedFile.split('/').includes('..') ||
      /[*?\[\]]/.test(normalizedFile)
    )
      invalid(index, 'file must be an exact repository-relative path without glob characters')
    return {
      file: normalizedFile,
      text: normalizeText(entry.text),
      reason: entry.reason.trim(),
      category: entry.category,
    }
  })
  const unique = new Map()
  for (const entry of entries) {
    const key = JSON.stringify([entry.file, entry.text])
    if (unique.has(key)) throw Error(`Duplicate allowlist entry in ${file}: ${entry.file} :: ${entry.text}`)
    unique.set(key, entry)
  }
  return { file, entries: [...unique.values()], used: new Set() }
}

function invalid(index, message) {
  throw Error(`Invalid allowlist entry ${index + 1}: ${message}`)
}

function nameOf(node) {
  if (!node) return undefined
  if (ts.isIdentifier(node) || ts.isStringLiteral(node)) return node.text
  return undefined
}

function calleeName(node) {
  if (ts.isIdentifier(node)) return node.text
  if (ts.isPropertyAccessExpression(node)) return node.name.text
  return undefined
}

function bindingNames(name) {
  if (ts.isIdentifier(name)) return [name.text]
  if (ts.isArrayBindingPattern(name) || ts.isObjectBindingPattern(name))
    return name.elements.flatMap((element) =>
      ts.isBindingElement(element) ? bindingNames(element.name) : [],
    )
  return []
}

function nearest(node, predicate) {
  for (let current = node.parent; current; current = current.parent) if (predicate(current)) return current
  return undefined
}

function insideCodeBlock(node) {
  return !!nearest(
    node,
    (parent) =>
      (ts.isJsxElement(parent) && ['pre', 'code'].includes(nameOf(parent.openingElement.tagName) ?? '')) ||
      (ts.isJsxSelfClosingElement(parent) && ['pre', 'code'].includes(nameOf(parent.tagName) ?? '')),
  )
}

function collectJsxValueIdentifiers(source) {
  const names = new Set()
  function collect(node) {
    if (ts.isIdentifier(node)) {
      const parent = node.parent
      const isPropertyName =
        (ts.isPropertyAccessExpression(parent) && parent.name === node) ||
        (ts.isPropertyAssignment(parent) && parent.name === node)
      if (!isPropertyName && !nearest(node, ts.isTypeNode)) names.add(node.text)
    }
    ts.forEachChild(node, collect)
  }
  function visitValues(node) {
    if (ts.isJsxExpression(node) && node.expression) collect(node.expression)
    else if (ts.isJsxAttribute(node) && node.initializer && ts.isJsxExpression(node.initializer))
      collect(node.initializer.expression)
    else ts.forEachChild(node, visitValues)
  }
  visitValues(source)
  return names
}

function stateInfo(source) {
  const values = new Map()
  const setters = new Map()
  function visit(node) {
    if (
      ts.isVariableDeclaration(node) &&
      ts.isArrayBindingPattern(node.name) &&
      node.initializer &&
      ts.isCallExpression(node.initializer) &&
      calleeName(node.initializer.expression) === 'useState'
    ) {
      const [value, setter] = node.name.elements
      if (value && ts.isIdentifier(value.name)) values.set(value.name.text, node)
      if (setter && ts.isIdentifier(setter.name))
        setters.set(setter.name.text, value && ts.isIdentifier(value.name) ? value.name.text : undefined)
    }
    ts.forEachChild(node, visit)
  }
  visit(source)
  return { values, setters }
}

function templateText(node) {
  let text = node.head.text
  for (const span of node.templateSpans) text += '${…}' + span.literal.text
  return normalizeText(text)
}

function unwrapExpression(node) {
  let current = node
  while (
    ts.isParenthesizedExpression(current) ||
    ts.isAsExpression(current) ||
    ts.isSatisfiesExpression(current) ||
    ts.isNonNullExpression(current)
  )
    current = current.expression
  return current
}

function collectStringTables(source) {
  const tables = new Map()
  function visit(node) {
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer) {
      const init = unwrapExpression(node.initializer)
      if (ts.isObjectLiteralExpression(init)) tables.set(node.name.text, init)
    }
    ts.forEachChild(node, visit)
  }
  visit(source)
  return tables
}

function tableStringLeaves(expression, after, leaves) {
  if (after.length && ts.isArrayLiteralExpression(expression)) {
    const step = after[0]
    if (step && step.index != null) {
      const element = expression.elements[step.index]
      if (element) tableStringLeaves(element, after.slice(1), leaves)
    }
    return
  }
  if (after.length && ts.isObjectLiteralExpression(expression)) {
    const step = after[0]
    if (step && step.name != null) {
      const property = expression.properties.find(
        (item) =>
          ts.isPropertyAssignment(item) &&
          (ts.isIdentifier(item.name) || ts.isStringLiteral(item.name)) &&
          item.name.text === step.name,
      )
      if (property) tableStringLeaves(property.initializer, after.slice(1), leaves)
    }
    return
  }
  if (after.length) return
  if (ts.isStringLiteral(expression) || ts.isNoSubstitutionTemplateLiteral(expression)) {
    leaves.push(expression)
    return
  }
  if (ts.isObjectLiteralExpression(expression)) {
    for (const property of expression.properties)
      if (
        ts.isPropertyAssignment(property) &&
        !(ts.isIdentifier(property.name) && property.name.text === 'className')
      )
        tableStringLeaves(property.initializer, [], leaves)
    return
  }
  if (ts.isConditionalExpression(expression)) {
    tableStringLeaves(expression.whenTrue, [], leaves)
    tableStringLeaves(expression.whenFalse, [], leaves)
    return
  }
  if (
    ts.isBinaryExpression(expression) &&
    (expression.operatorToken.kind === ts.SyntaxKind.BarBarToken ||
      expression.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken)
  ) {
    tableStringLeaves(expression.left, [], leaves)
    tableStringLeaves(expression.right, [], leaves)
  }
}

function dynamicTrTableLeaves(argument, tables) {
  let target = unwrapExpression(argument)
  if (ts.isConditionalExpression(target)) {
    return [
      ...dynamicTrTableLeaves(target.whenTrue, tables),
      ...dynamicTrTableLeaves(target.whenFalse, tables),
    ]
  }
  if (
    ts.isBinaryExpression(target) &&
    (target.operatorToken.kind === ts.SyntaxKind.BarBarToken ||
      target.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken)
  ) {
    return [...dynamicTrTableLeaves(target.left, tables), ...dynamicTrTableLeaves(target.right, tables)]
  }
  if (!ts.isElementAccessExpression(target) && !ts.isPropertyAccessExpression(target)) return []
  const path = []
  let current = target
  while (ts.isElementAccessExpression(current) || ts.isPropertyAccessExpression(current)) {
    if (ts.isPropertyAccessExpression(current)) path.unshift({ name: current.name.text })
    else if (ts.isNumericLiteral(current.argumentExpression))
      path.unshift({ index: Number(current.argumentExpression.text) })
    else path.unshift(undefined)
    current = current.expression
  }
  current = unwrapExpression(current)
  if (!ts.isIdentifier(current) || !tables.has(current.text)) return []
  const dynamicIndex = path.indexOf(undefined)
  if (dynamicIndex < 0) return []
  const after = path.slice(dynamicIndex + 1)
  const leaves = []
  for (const property of tables.get(current.text).properties)
    if (ts.isPropertyAssignment(property)) tableStringLeaves(property.initializer, after, leaves)
  return leaves
}

function returnStringLeaves(expression, leaves) {
  const target = unwrapExpression(expression)
  if (ts.isStringLiteral(target) || ts.isNoSubstitutionTemplateLiteral(target)) {
    leaves.push(target)
    return
  }
  if (ts.isTemplateExpression(target)) {
    for (const part of [target.head, ...target.templateSpans.map((span) => span.literal)])
      leaves.push(part)
    return
  }
  if (ts.isConditionalExpression(target)) {
    returnStringLeaves(target.whenTrue, leaves)
    returnStringLeaves(target.whenFalse, leaves)
    return
  }
  if (
    ts.isBinaryExpression(target) &&
    (target.operatorToken.kind === ts.SyntaxKind.BarBarToken ||
      target.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken)
  ) {
    returnStringLeaves(target.left, leaves)
    returnStringLeaves(target.right, leaves)
  }
}

function literalText(node) {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return normalizeText(node.text)
  if (ts.isTemplateExpression(node)) return templateText(node)
  return undefined
}

function trContext(node) {
  const call = nearest(
    node,
    (parent) => ts.isCallExpression(parent) && calleeName(parent.expression) === 'tr',
  )
  if (!call || !call.arguments.length) return undefined
  const argument = call.arguments[0]
  if (node.getStart() < argument.getStart() || node.getEnd() > argument.getEnd()) return undefined
  let keyExpression = argument
  while (ts.isParenthesizedExpression(keyExpression)) keyExpression = keyExpression.expression
  if (keyExpression === node && (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)))
    return { dynamic: false }
  if (
    (ts.isConditionalExpression(keyExpression) ||
      (ts.isBinaryExpression(keyExpression) &&
        (keyExpression.operatorToken.kind === ts.SyntaxKind.BarBarToken ||
          keyExpression.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken))) &&
    (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node))
  )
    return { dynamic: false }
  return { dynamic: true }
}

function candidateContext(node, source, jsxNames, state) {
  if (insideCodeBlock(node) || nearest(node, ts.isTypeNode)) return undefined
  const translated = trContext(node)
  if (translated) return { kind: 'tr', ...translated }

  const attribute = nearest(node, ts.isJsxAttribute)
  if (attribute) {
    const name = nameOf(attribute.name)?.toLowerCase()
    if (VISIBLE_ATTRIBUTES.has(name)) return { kind: 'jsx-attribute' }
  }
  if (!attribute && nearest(node, ts.isJsxExpression)) return { kind: 'jsx-expression' }

  const declaration = nearest(node, ts.isVariableDeclaration)
  if (declaration?.initializer && node.getStart() >= declaration.initializer.getStart()) {
    const names = bindingNames(declaration.name)
    if (names.some((name) => jsxNames.has(name))) {
      const isState = state.values.has(names[0])
      return { kind: isState ? 'state' : 'dynamic' }
    }
  }

  const call = nearest(node, (parent) => ts.isCallExpression(parent) || ts.isNewExpression(parent))
  if (call) {
    const name = calleeName(call.expression)
    if (name === 'Error' || name === 'TypeError' || name === 'RangeError') return { kind: 'error-message' }
    if (UI_SINKS.has(name)) return { kind: 'ui-message' }
    if (ts.isCallExpression(call) && state.setters.has(name)) {
      const value = state.setters.get(name)
      if (value && jsxNames.has(value)) return { kind: 'state' }
    }
  }
  return undefined
}

function sourceContext(source, node) {
  const raw = node.getText(source)
  const line = source.getLineAndCharacterOfPosition(node.getStart(source)).line
  const sourceLine = source.text.split(/\r?\n/)[line]?.trim()
  const firstRawLine = raw
    .split(/\r?\n/)
    .map((part) => part.trim())
    .find(Boolean)
  const context = normalizeText(sourceLine || firstRawLine || raw)
  return context.length > 240 ? context.slice(0, 237) + '…' : context
}

function makeCandidate(source, file, node, text, kind) {
  const position = source.getLineAndCharacterOfPosition(node.getStart(source))
  const line = position.line + 1
  const column = position.character + 1
  const normalized = normalizeText(text)
  const id = createHash('sha256')
    .update(`${file}\0${line}\0${column}\0${kind}\0${normalized}`)
    .digest('hex')
    .slice(0, 16)
  return {
    id,
    file,
    line,
    column,
    text: normalized,
    raw: node.getText(source).replace(/\r\n/g, '\n'),
    kind,
    context: sourceContext(source, node),
  }
}

function classify(candidate, context, dictionary, allowlist, incomplete) {
  const base = { ...candidate, category: undefined, reason: '', blocking: true, allowlisted: false }
  if (context.kind === 'tr' || context.kind === 'tr-table' || context.kind === 'function-return') {
    if (context.kind === 'function-return' || context.dynamic) {
      base.category = context.kind === 'function-return' ? 'needs-translation' : 'manual-review'
      base.reason =
        context.kind === 'function-return'
          ? '函数直接返回的中文未经过 tr()，即使词典有条目也不会切换语言'
          : '动态 tr() 键，需确认运行时文案与词典键'
      return base
    }
    if (dictionary.has(candidate.text)) {
      if (incomplete?.has(candidate.text)) {
        base.category = 'needs-translation'
        base.reason = '词典键缺少英文或日文译值'
        return base
      }
      base.category = 'covered'
      base.reason =
        context.kind === 'tr-table'
          ? '经 tr() 动态查表的记录值在词典中有三语条目'
          : '已由 tr() 引用，且词典包含该键'
      base.blocking = false
      return base
    }
    base.category = 'needs-translation'
    base.reason =
      context.kind === 'tr-table'
        ? '经 tr() 动态查表的记录值不在词典中'
        : 'tr() 引用的文案不在词典中'
    return base
  }

  const key = JSON.stringify([candidate.file, candidate.text])
  const allowed = allowlist.entries.find((entry) => JSON.stringify([entry.file, entry.text]) === key)
  if (allowed) {
    allowlist.used.add(key)
    base.category = allowed.category
    base.reason = `allowlist：${allowed.reason}`
    base.blocking = false
    base.allowlisted = true
    return base
  }

  if (context.kind === 'error-message') {
    base.category = 'manual-review'
    base.reason = '异常消息可能通过 UI 呈现，需确认展示路径后翻译或明确豁免'
    return base
  }
  base.category = 'needs-translation'
  base.reason =
    context.kind === 'state' || context.kind === 'dynamic'
      ? '动态状态或映射文案会进入 JSX，需迁移到 tr() 与词典'
      : '用户可见中文尚未通过 tr() 覆盖'
  return base
}

function scanFile(file, text, dictionary, allowlist, incomplete) {
  const source = parseSource(file, text)
  const jsxNames = collectJsxValueIdentifiers(source)
  const state = stateInfo(source)
  const tables = collectStringTables(source)
  const candidates = []
  const seen = new Set()
  function add(node, value, forcedKind, contextOverride) {
    const normalized = normalizeText(value)
    if (!hasHan(normalized)) return
    const context =
      contextOverride ??
      (forcedKind === 'jsx-text'
        ? insideCodeBlock(node)
          ? undefined
          : { kind: forcedKind }
        : candidateContext(node, source, jsxNames, state))
    if (!context) return
    const kind = forcedKind ?? context.kind
    const key = `${node.getStart(source)}:${node.getEnd()}`
    if (seen.has(key)) return
    seen.add(key)
    candidates.push(
      classify(makeCandidate(source, file, node, normalized, kind), context, dictionary, allowlist, incomplete),
    )
  }
  function addTrTableLeaves(argument) {
    for (const leaf of dynamicTrTableLeaves(argument, tables)) {
      const textValue = ts.isStringLiteral(leaf) || ts.isNoSubstitutionTemplateLiteral(leaf) ? leaf.text : undefined
      if (textValue == null) continue
      add(leaf, textValue, 'tr-table', { kind: 'tr-table' })
    }
  }
  function visit(node) {
    if (ts.isJsxText(node)) add(node, node.text, 'jsx-text')
    else if (ts.isPropertyAssignment(node) && ts.isStringLiteral(node.name)) {
      ts.forEachChild(node.initializer, visit)
    } else if (
      ts.isCallExpression(node) &&
      calleeName(node.expression) === 'tr' &&
      node.arguments.length
    ) {
      const argument = node.arguments[0]
      if (!ts.isStringLiteral(argument) && !ts.isNoSubstitutionTemplateLiteral(argument))
        addTrTableLeaves(argument)
    } else if (
      ts.isReturnStatement(node) &&
      node.expression &&
      !nearest(node, (parent) => ts.isJsxElement(parent) || ts.isJsxSelfClosingElement(parent))
    ) {
      const leaves = []
      returnStringLeaves(node.expression, leaves)
      for (const leaf of leaves) {
        const textValue =
          ts.isStringLiteral(leaf) || ts.isNoSubstitutionTemplateLiteral(leaf) ? leaf.text : undefined
        if (textValue == null || !hasHan(textValue)) continue
        if (nearest(leaf, (parent) => ts.isCallExpression(parent) && calleeName(parent.expression) === 'tr'))
          continue
        if (nearest(leaf, (parent) => ts.isJsxElement(parent) || ts.isJsxSelfClosingElement(parent))) continue
        add(leaf, textValue, 'function-return', { kind: 'function-return' })
      }
    } else if (
      ts.isStringLiteral(node) ||
      ts.isNoSubstitutionTemplateLiteral(node) ||
      ts.isTemplateExpression(node)
    )
      add(node, literalText(node))
    ts.forEachChild(node, visit)
  }
  visit(source)
  return candidates
}

function sortCandidates(candidates) {
  return candidates.sort(
    (a, b) =>
      compareText(a.file, b.file) ||
      a.line - b.line ||
      a.column - b.column ||
      compareText(a.kind, b.kind) ||
      compareText(a.text, b.text),
  )
}

function countBy(candidates) {
  const counts = Object.fromEntries(CATEGORIES.map((category) => [category, 0]))
  for (const candidate of candidates) counts[candidate.category]++
  return counts
}

export function buildReport(options) {
  const cwd = options.cwd ?? process.cwd()
  const dictionaryInfo = readDictionary(options.dictionary, cwd)
  const dictionary = new Set(dictionaryInfo.keys)
  const incomplete = new Set(dictionaryInfo.incomplete)
  const allowlist = loadAllowlist(options.allowlist, cwd)
  const files = listSourceFiles(options.root, cwd)
  const exclusions = []
  const candidates = []
  const dictionaryFile = projectPath(options.dictionary, cwd)
  for (const path of files) {
    const file = projectPath(path, cwd)
    if (file === dictionaryFile) continue
    const reason = exclusionReason(file)
    if (reason) {
      exclusions.push({ file, reason })
      continue
    }
    candidates.push(...scanFile(file, readFileSync(path, 'utf8'), dictionary, allowlist, incomplete))
  }
  sortCandidates(candidates)
  exclusions.sort((a, b) => compareText(a.file, b.file))
  const byFile = {}
  for (const candidate of candidates) {
    const count = byFile[candidate.file] ?? {
      total: 0,
      covered: 0,
      'needs-translation': 0,
      'non-ui': 0,
      'manual-review': 0,
    }
    count.total++
    count[candidate.category]++
    byFile[candidate.file] = count
  }
  const byCategory = countBy(candidates)
  const blocking = candidates.filter((candidate) => candidate.blocking).length
  const unusedAllowlist = allowlist.entries
    .filter((entry) => !allowlist.used.has(JSON.stringify([entry.file, entry.text])))
    .map(({ file, text, reason, category }) => ({ file, text, reason, category }))
  return {
    schemaVersion: 1,
    root: posix(options.root),
    dictionary: { file: dictionaryInfo.file, keys: dictionaryInfo.keys.length },
    allowlist: allowlist.file,
    summary: {
      scannedFiles: files.filter(
        (path) =>
          extname(path) === '.tsx' &&
          projectPath(path, cwd) !== dictionaryFile &&
          !exclusionReason(projectPath(path, cwd)),
      ).length,
      excludedFiles: exclusions.length,
      candidates: candidates.length,
      uniqueText: new Set(candidates.map((candidate) => candidate.text)).size,
      blocking,
      byCategory,
      byKind: Object.fromEntries(
        Object.entries(
          candidates.reduce((counts, candidate) => {
            counts[candidate.kind] = (counts[candidate.kind] ?? 0) + 1
            return counts
          }, {}),
        ).sort(([a], [b]) => compareText(a, b)),
      ),
    },
    exclusions,
    unusedAllowlist,
    byFile,
    candidates,
  }
}

function markdownEscape(value) {
  return String(value)
    .replaceAll('|', '\\|')
    .replaceAll('`', '\\`')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('\n', ' ')
}

export function renderMarkdown(report) {
  const { summary } = report
  const lines = [
    '# 三语静态检查报告',
    '',
    '本报告由 `node scripts/check-i18n.mjs --report` 生成；不包含时间戳，重复运行结果一致。',
    '',
    `- 扫描根：\`${report.root}\``,
    `- 词典：\`${report.dictionary.file}\`，${report.dictionary.keys} 个键`,
    `- 扫描 TSX：${summary.scannedFiles} 个；明确排除：${summary.excludedFiles} 个文件`,
    `- 候选：${summary.candidates} 处 / ${summary.uniqueText} 个不同文本；阻塞项：${summary.blocking}`,
    '',
    '## 分类统计',
    '',
    '| 分类 | 数量 | 是否阻塞 --check |',
    '| --- | ---: | --- |',
    `| 已由 tr() 覆盖 | ${summary.byCategory.covered} | 否 |`,
    `| 需翻译 | ${summary.byCategory['needs-translation']} | 是 |`,
    `| 非 UI / 示例 | ${summary.byCategory['non-ui']} | 否 |`,
    `| 需人工判断 | ${summary.byCategory['manual-review']} | 是（未被 allowlist 豁免时） |`,
    '',
    '## 按文件统计',
    '',
    '| 文件 | 候选 | 已覆盖 | 需翻译 | 非 UI / 示例 | 需人工判断 |',
    '| --- | ---: | ---: | ---: | ---: | ---: |',
    ...Object.entries(report.byFile).map(
      ([file, count]) =>
        `| \`${markdownEscape(file)}\` | ${count.total} | ${count.covered} | ${count['needs-translation']} | ${count['non-ui']} | ${count['manual-review']} |`,
    ),
    '',
    '## 候选明细',
    '',
    '| 文件:行:列 | 分类 | 类型 | 候选文本 | 上下文 | 理由 |',
    '| --- | --- | --- | --- | --- | --- |',
    ...report.candidates.map(
      (candidate) =>
        `| \`${markdownEscape(`${candidate.file}:${candidate.line}:${candidate.column}`)}\` | ${candidate.category} | ${candidate.kind} | ${markdownEscape(candidate.text)} | ${markdownEscape(candidate.context)} | ${markdownEscape(candidate.reason)} |`,
    ),
    '',
    '## 明确排除',
    '',
    ...report.exclusions.map((entry) => `- \`${markdownEscape(entry.file)}\`：${entry.reason}`),
    '',
    '## 后续翻译入口',
    '',
    '1. 先处理 `needs-translation`：把 JSX 文案接入 `tr()`，并在 `apps/web/src/translations.ts` 增加中文、英文、日文三语键值。',
    '2. 再核对 `manual-review`：确认异常或动态键的实际展示路径；需要翻译的迁移到词典，明确非 UI 的写入 allowlist。',
    '3. allowlist 只接受精确文件与文本，必须填写理由，不支持正则或通配符。',
    '4. 翻译批次完成后，用 `node scripts/check-i18n.mjs --check` 替换 CI 中的报告步骤，或运行 `pnpm run check:i18n:strict`。',
    '',
  ]
  return lines.join('\n')
}

export function writeReports(report, path) {
  const jsonPath = resolve(path)
  const markdownPath = jsonPath.replace(/\.[^./\\]+$/, '') + '.md'
  mkdirSync(dirname(jsonPath), { recursive: true })
  writeFileSync(jsonPath, JSON.stringify(report, null, 2) + '\n', 'utf8')
  writeFileSync(markdownPath, renderMarkdown(report), 'utf8')
  return { jsonPath, markdownPath }
}

function printSummary(report, reportPaths) {
  const { summary } = report
  console.log(
    `i18n: ${summary.candidates} candidates (${summary.uniqueText} unique), ${summary.blocking} blocking; ` +
      `covered=${summary.byCategory.covered}, needs-translation=${summary.byCategory['needs-translation']}, ` +
      `non-ui=${summary.byCategory['non-ui']}, manual-review=${summary.byCategory['manual-review']}`,
  )
  if (reportPaths)
    console.log(
      `i18n reports: ${posix(reportPaths.jsonPath)}\ni18n reports: ${posix(reportPaths.markdownPath)}`,
    )
  if (report.unusedAllowlist.length)
    console.log(`i18n: ${report.unusedAllowlist.length} unused allowlist entries (listed in the report)`)
}

export function main(argv = process.argv.slice(2), cwd = process.cwd()) {
  try {
    const options = parseArgs(argv)
    if (options.help) {
      console.log(usage())
      return 0
    }
    options.cwd = cwd
    const report = buildReport(options)
    const reportPaths = options.report ? writeReports(report, fromCwd(cwd, options.report)) : undefined
    printSummary(report, reportPaths)
    if (options.check && report.summary.blocking) {
      console.error('i18n check failed: unresolved UI candidates remain.')
      for (const candidate of report.candidates.filter((entry) => entry.blocking).slice(0, 25))
        console.error(
          `  ${candidate.file}:${candidate.line}:${candidate.column} [${candidate.category}] ${candidate.text}`,
        )
      const remaining = report.summary.blocking - 25
      if (remaining > 0) console.error(`  … and ${remaining} more; see the report for the complete list.`)
      return 1
    }
    return 0
  } catch (error) {
    console.error(`i18n: ${error instanceof Error ? error.message : String(error)}`)
    return 2
  }
}

const invokedDirectly = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (invokedDirectly) process.exitCode = main()
