-- GitHub's numeric id survives a rename or transfer; the name does not.
ALTER TABLE projects ADD COLUMN github_id bigint NOT NULL UNIQUE;
-- A freed name can be reused, so only installed repos hold their name.
DROP INDEX projects_repo_key;
CREATE UNIQUE INDEX projects_repo_key ON projects (lower(repo_full_name)) WHERE enabled;
