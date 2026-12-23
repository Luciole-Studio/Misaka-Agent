export type SkillSupport = 'supported' | 'partial' | 'restricted'
export type SkillParameterType = 'string' | 'boolean' | 'integer' | 'object' | 'string_list'
export type SkillPermission = 'local.read' | 'local.write' | 'network.read' | 'network.write'
export type SkillExecutionMode = 'read' | 'preview-execute' | 'read-or-preview-execute'

export interface SkillParameter {
  name: string
  type: SkillParameterType
  required: boolean
  description: string
  choices?: string[]
}

export interface SkillCost {
  network: 'none' | 'read' | 'write'
  model: 'none' | 'optional' | 'required'
  billing: 'none' | 'provider' | 'remote'
}

export interface SkillOperation {
  id: string
  parameters: SkillParameter[]
  permissions: SkillPermission[]
  cost: SkillCost
  recipient: string
  guiPath: string
  executionMode: SkillExecutionMode
  recovery: string
  support: SkillSupport
  reason: string
}

export interface SkillCatalog {
  operations: SkillOperation[]
  scope: { workspaceId: string; role: string; storage: string }
}

export interface SkillArguments {
  name?: string
  query?: string
  source?: string
  category?: string
  location?: string
  version?: string
  force?: boolean
  restore?: boolean
  dry_run?: boolean
  consolidate?: boolean
  online?: boolean
  expected_digest?: string
  reason?: string
  repo?: string
  protect_ids?: string[]
  snapshot?: Record<string, unknown>
  remote_origin?: string
}

export interface SkillRequest {
  requestId: string
  operation: string
  arguments: SkillArguments
  confirmation?: string
}

export type SkillReceiptStatus = 'previewed' | 'completed' | 'accepted' | 'rejected' | 'unknown'

export interface SkillPreview {
  readOnly?: boolean
  scope?: { workspaceId: string; role: string; storage: string }
  target?: Record<string, unknown>
  baseDigest?: string
  remoteOrigin?: string
  changes?: Record<string, unknown>
  permissions?: SkillPermission[]
  cost?: SkillCost
  recipient?: string
  recovery?: string
  support?: SkillSupport
  reason?: string
}

export interface SkillReceipt {
  requestId: string
  operation: string
  status: SkillReceiptStatus
  preview?: SkillPreview
  result?: Record<string, unknown>
  error?: string
  confirmation?: string
  baseDigest?: string
  remoteOrigin?: string
}

export const skillOperationIds = [
  'adopt',
  'approve',
  'archive',
  'audit',
  'backup',
  'backups',
  'bundled-diff',
  'bundled-modified',
  'bundled-opt-in',
  'bundled-opt-out',
  'bundled-remove',
  'bundled-reset',
  'bundled-sync',
  'curator-pause',
  'curator-resume',
  'curator-run',
  'curator-status',
  'generation-activate',
  'generation-status',
  'hub-browse',
  'hub-inspect',
  'hub-install',
  'hub-installed',
  'hub-publish',
  'hub-search',
  'hub-snapshot-export',
  'hub-snapshot-import',
  'hub-uninstall',
  'hub-update',
  'hub-update-check',
  'ledger',
  'list',
  'mode',
  'optional-list',
  'optional-restore',
  'org-clear',
  'org-propose',
  'org-pull',
  'pending',
  'pin',
  'reject',
  'restore',
  'restore-backup',
  'rollback',
  'scan',
  'setup',
  'sync-device',
  'sync-off',
  'sync-on',
  'sync-pull',
  'sync-push',
  'sync-status',
  'tap-add',
  'tap-list',
  'tap-remove',
  'unpin',
  'usage',
] as const

export type SkillOperationId = (typeof skillOperationIds)[number]
