-- 091: remember which owners proved their mobile number by SMS code.
--
-- Nullable on purpose: accounts that signed up before the SMS step stay NULL.
-- Checking them at next login is a separate change. No index and no foreign
-- key: nothing queries by this column, it is only read alongside the user row.
ALTER TABLE users ADD COLUMN IF NOT EXISTS phone_verified_at timestamptz;
