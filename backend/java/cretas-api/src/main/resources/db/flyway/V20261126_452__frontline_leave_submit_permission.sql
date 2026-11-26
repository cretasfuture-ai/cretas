-- Fixed defaults need no tenant-level grant rows. A factory's future opt-out is a live
-- enabled=false override, with the same tenant/role/intent key and audit fields as grants.
ALTER TABLE ai_frontline_intent_grants
    ADD COLUMN enabled BOOLEAN NOT NULL DEFAULT TRUE;

-- Change only standard leave-submit configurations. Preserve distinct custom permissions.
-- Rollback: restore the saved permission where the row still carries this migration's value.
-- Dropping enabled also discards post-release opt-outs. Before dropping it, archive the
-- false rows and delete them so a legacy binary cannot read an opt-out as an explicit grant.
CREATE TABLE ai_leave_submit_permission_bak_20261126 AS
SELECT id, required_permission AS old_required_permission
FROM ai_intent_configs
WHERE intent_code = 'HR_LEAVE_SUBMIT' AND tool_name = 'hr_leave_submit'
  AND deleted_at IS NULL
  AND COALESCE(btrim(required_permission), '') IN ('', 'hr:read,hr:read_write');

UPDATE ai_intent_configs AS c
SET required_permission = 'hr:leave_submit_self,hr:read_write', updated_at = NOW()
FROM ai_leave_submit_permission_bak_20261126 AS b
WHERE c.id = b.id;
