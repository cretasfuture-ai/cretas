-- B381: the existing AR/AP amount gate requires finance:read plus price visibility.
-- Factory and employee overrides continue to take precedence over these defaults.
INSERT INTO platform_role_permissions (role_code, module_code, permission_level, created_at, updated_at)
VALUES ('sales_manager', 'finance', 'r', NOW(), NOW()),
       ('procurement_manager', 'finance', 'r', NOW(), NOW())
ON CONFLICT (role_code, module_code) DO UPDATE
SET permission_level = CASE
                           WHEN platform_role_permissions.deleted_at IS NULL
                            AND platform_role_permissions.permission_level = 'w' THEN 'rw'
                           ELSE 'r'
                       END,
    updated_at = NOW(),
    deleted_at = NULL
WHERE platform_role_permissions.deleted_at IS NOT NULL
   OR platform_role_permissions.permission_level IN ('-', 'w');
