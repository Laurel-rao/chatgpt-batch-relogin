export type ParsedCredentialLine = {
  email: string
  password: string
  totp: string
}

const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/
const EMAIL_LABEL_RE = /(?:账号|邮箱|账户|email|account|user)\s*[:：=]?\s*/i
const PASSWORD_LABEL_RE = /(?:密码|password|passwd|pwd)\s*[:：=]?\s*/i
const TOTP_LABEL_RE =
  /(?:密钥|秘钥|2fa(?:[_\s-]?secret)?|totp(?:[_\s-]?secret)?|secret)\s*[:：=]?\s*/i
const TOTP_RE = /^[A-Za-z2-7]{16,}$/

function plainEmail(value: string): boolean {
  const email = value.trim()
  if (!email || /\s/.test(email) || email.includes("|") || email.includes("----")) {
    return false
  }
  const at = email.indexOf("@")
  if (at <= 0) {
    return false
  }
  const domain = email.slice(at + 1)
  return domain.includes(".") && !domain.includes("@")
}

function cleanTotp(value: string): string {
  const secret = value.trim()
  if (!secret) {
    return ""
  }
  return secret.split(/\s+/)[0] ?? ""
}

function looksLikeTotp(value: string): boolean {
  return TOTP_RE.test(cleanTotp(value).replace(/\s+/g, ""))
}

function fromDelimiter(
  line: string,
  sep: string
): ParsedCredentialLine | null {
  if (!line.includes(sep)) {
    return null
  }
  const first = line.indexOf(sep)
  const email = line.slice(0, first).trim()
  const rest = line.slice(first + sep.length)
  const second = rest.indexOf(sep)
  const password = (second === -1 ? rest : rest.slice(0, second)).trim()
  const totp = cleanTotp(second === -1 ? "" : rest.slice(second + sep.length))
  if (!email || !password) {
    return null
  }
  return { email, password, totp }
}

function fromLabeled(line: string): ParsedCredentialLine | null {
  const passwordLabel = PASSWORD_LABEL_RE.exec(line)
  if (!passwordLabel) {
    return null
  }

  let email = ""
  const emailLabel = EMAIL_LABEL_RE.exec(line)
  if (emailLabel) {
    const labeledEmail = line.slice(emailLabel.index + emailLabel[0].length).match(EMAIL_RE)
    if (labeledEmail) {
      email = labeledEmail[0]
    }
  }
  if (!email) {
    const found = line.match(EMAIL_RE)
    if (found) {
      email = found[0]
    }
  }
  if (!plainEmail(email)) {
    return null
  }

  const afterPassword = passwordLabel.index + passwordLabel[0].length
  const totpLabel = TOTP_LABEL_RE.exec(line.slice(afterPassword))
  const passwordEnd = totpLabel
    ? afterPassword + totpLabel.index
    : line.length
  const password = line.slice(afterPassword, passwordEnd).trim()
  const totp = totpLabel
    ? cleanTotp(line.slice(afterPassword + totpLabel.index + totpLabel[0].length))
    : ""
  if (!password) {
    return null
  }
  return { email, password, totp }
}

function fromWhitespace(line: string): ParsedCredentialLine | null {
  const parts = (line.includes("\t") ? line.split("\t") : line.split(/\s+/))
    .map((part) => part.trim())
    .filter(Boolean)
  if (parts.length < 2 || !plainEmail(parts[0] ?? "")) {
    return null
  }
  if (parts.length === 2) {
    return { email: parts[0] ?? "", password: parts[1] ?? "", totp: "" }
  }
  const last = parts[parts.length - 1] ?? ""
  if (looksLikeTotp(last)) {
    const password = parts.slice(1, -1).join(" ").trim()
    if (password) {
      return { email: parts[0] ?? "", password, totp: cleanTotp(last) }
    }
  }
  const password = parts.slice(1).join(" ").trim()
  return password ? { email: parts[0] ?? "", password, totp: "" } : null
}

export function parseCredentialLine(raw: string): ParsedCredentialLine | null {
  const line = raw.trim()
  if (!line) {
    return null
  }

  const delimited = ["----", "|"]
    .map((sep) => fromDelimiter(line, sep))
    .filter((item): item is ParsedCredentialLine => item != null)

  const preferred = delimited.find(
    (item) => item.password && plainEmail(item.email)
  )
  if (preferred) {
    return preferred
  }
  const fallback = delimited.find((item) => item.email && item.password)
  if (fallback) {
    return fallback
  }

  return fromLabeled(line) ?? fromWhitespace(line)
}

export function displayEmail(value: string): string {
  const parsed = parseCredentialLine(value)
  if (parsed && plainEmail(parsed.email)) {
    return parsed.email
  }
  return value
}

export function credentialLineKind(
  raw: string
): "empty" | "recognized" | "ignored" {
  if (!raw.trim()) {
    return "empty"
  }
  return parseCredentialLine(raw) ? "recognized" : "ignored"
}
