-- B381: seed a role list for AR/AP balances and credit amounts.
-- Preserve the legacy finance-read and price-view intersection, plus sales and procurement.
INSERT INTO factory_thresholds
  (factory_id, threshold_key, category, value_type, threshold_value, default_value, description)
VALUES
  ('*', 'finance.permission.ar_ap_amount_view', 'FINANCE', 'STRING',
   'finance_manager,dispatcher,department_admin,sales_manager,procurement_manager',
   'finance_manager,dispatcher,department_admin,sales_manager,procurement_manager',
   '往来金额查看：填写逗号分隔的英文岗位码。清空岗位名单后，仅厂长及有本厂访问权的平台账号可见')
ON CONFLICT (factory_id, threshold_key) WHERE deleted_at IS NULL DO NOTHING;
