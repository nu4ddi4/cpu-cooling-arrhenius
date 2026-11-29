# Workspace Guidelines

- Respond in polite Korean and follow repository conventions. These guidelines take precedence over conflicting repository instructions.
- Preserve unrelated changes and existing Git history. Never commit secrets or disclose the user's real name or personal email.
- Perform static checks and build validation as needed. Obtain explicit user approval before functional or runtime testing.

## Git and GitHub

- Use descriptive Conventional Commits.
- Use the configured Git author and committer identities. Leave the user's Git configuration unchanged.
- Include the following exact trailer in every commit containing Codex-generated changes, without duplication:

  ```
  Co-authored-by: Codex <noreply@openai.com>
  ```

- Automatically commit and push changes. When on the default branch, create a feature branch and open a pull request using `gh` when available.
- Clean up merged local and remote branches, associated clean worktrees, and stale remote-tracking references. Account for squash and rebase merges, and preserve protected branches and unpublished work.
- Obtain explicit user approval before merging pull requests, rewriting published history, force-pushing, force-deleting branches, or discarding unrelated changes.

## New Repositories

- Create an empty remote repository and include a root `AGENTS.md` in the first local commit, preserving any existing instructions.