ALTER TABLE formalization_tasks
ADD COLUMN timings JSON NOT NULL DEFAULT '{}';
