import json

from dataforge.configure import TerraformPlanner


def test_tfvars_prod(tmp_path):
    rec = {"id": "db-1", "request": {"name": "cards", "team": "payments", "engine": "postgres", "plan": "medium",
                                     "environment": "prod", "high_availability": True, "backup_retention_days": 14,
                                     "encryption_at_rest": True, "data_classification": "pii"}}
    planner = TerraformPlanner(out_dir=tmp_path)
    out = planner.plan(rec, "payments_cards_prod")
    tv = json.loads(open(out["tfvars"]).read())
    assert tv["identifier"] == "payments-cards-prod"
    assert tv["instance_class"] == "db.m7g.large" and tv["multi_az"] and tv["deletion_protection"]
    assert tv["tags"]["data_classification"] == "pii" and tv["tags"]["managed_by"] == "dataforge"
