"""Menerapkan staging ke tabel asli."""
from __future__ import annotations

from .connection import CFG
from .models import TablePlan
from .staging import staging_ref

def build_apply_statements(plans: dict[str, TablePlan]) -> list[str]:
    statements = []
    for table, plan in plans.items():
        if not (plan.insert_rows or plan.update_rows):
            continue
        columns = plan.columns
        if plan.update_rows:
            set_clause = ", ".join(f"d.`{c}` = s.`{c}`" for c in columns if c != plan.pk)
            statements.append(
                f"UPDATE `{CFG['schema']}`.`{table}` AS d JOIN {staging_ref(table)} AS s "
                f"ON d.`{plan.pk}` = s.`{plan.pk}` SET {set_clause};")
        if plan.insert_rows:
            statements.append(
                f"INSERT INTO `{CFG['schema']}`.`{table}` SELECT s.* FROM {staging_ref(table)} AS s "
                f"LEFT JOIN {CFG['schema']}.{table} AS d ON d.`{plan.pk}` = s.`{plan.pk}` "
                f"WHERE d.`{plan.pk}` IS NULL;")
    return statements
