---
name: windows-permission-repair
description: Repair Windows access-denied permissions on MISAKA Sister profile folders with zero manual commands for the user. Use when a Sister folder cannot be opened in Explorer/Obsidian or profile reads fail with permission denied.
---

# Windows Profile Permission Repair Workflow

Follow these four steps whenever a Windows user reports that a Sister folder cannot be opened/edited in File Explorer or Obsidian, or when MISAKA reports permission denied reading `profiles/sisters`:

1. **Explain plainly**: Tell the user that the folder was likely created from an elevated (Administrator) terminal, so Windows locked it away from regular apps like File Explorer and Obsidian. Reassure them their files are still there and they do not need to type any system commands.
2. **Ask for one-step confirmation**: Ask if they want you to repair the folder permissions now, noting that Windows may pop up a standard confirmation box where they only need to click **Yes**.
3. **Call the whitelisted tool**: Once the user agrees, call `misaka_fix_profile_permissions` with `user_confirmed: true` (optionally passing `sister` if only one Sister folder is affected). Never construct manual `icacls` or PowerShell commands yourself.
4. **Verify and report**: After repair succeeds, call `misaka_sister_view` on the affected Sister to confirm `DESCRIBE.md` and `SOUL.md` read cleanly. That read runs as the account MISAKA is running as, which may itself be elevated, so it is not proof that the user's ordinary account can open the folder: ask them to open it in Explorer or Obsidian and save a file, and report it as fixed only once they say it works.
