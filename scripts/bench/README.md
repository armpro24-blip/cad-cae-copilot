# Restore solver archives for benchmark replay

The [manifest](solver_archives.json) lists the six archive paths, sizes and SHA-256 hashes. From the repository root, choose a source for missing files:

- **Local Git history (default):** Run `python scripts/restore_solver_archives.py` to restore files from the commit in the manifest.
- **Downloaded files:** Save all six [release assets](https://github.com/armpro24-blip/cad-cae-copilot/releases/tag/benchmark-assets-1) in one directory with their original filenames. Run `python scripts/restore_solver_archives.py --from-dir DIRECTORY` with that directory's path.

To verify all six files in the checkout without writing anything, run `python scripts/restore_solver_archives.py --check`.
