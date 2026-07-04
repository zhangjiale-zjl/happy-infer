# Project Agent Instructions

## Installing Pets

When the user asks to install project pets, install every pet directory under `pets/`
into Codex as a usable custom pet, not just as a copied asset folder.

For each `pets/<pet-id>/` directory:

1. Ensure the pet has a Codex manifest at `pet.json`.
   - Use the Codex custom pet format with `id`, `displayName`, `description`,
     `spritesheetPath`, `frame`, and `animations`.
   - `spritesheetPath` should point to `spritesheet.webp` in the pet root.
   - `frame.width * frame.columns` and `frame.height * frame.rows` must exactly
     match the spritesheet dimensions.
   - Override all Codex default animation names when the spritesheet does not
     use the default 8x9 frame grid: `idle`, `running-right`, `running-left`,
     `waving`, `jumping`, `failed`, `waiting`, `running`, `review`,
     `move_right`, `move_left`, `wave`, `bounce`, and `sad`.
2. Include `avatar.json` with the same content as `pet.json` for compatibility
   with older Codex builds that still look under `~/.codex/avatars/<pet-id>/`.
3. Ensure `spritesheet.webp` exists in the pet root. It may duplicate the source
   file from `assets/` when the original asset uses a longer filename.
4. Install the pet to both:
   - `~/.codex/pets/<pet-id>/`
   - `~/.codex/avatars/<pet-id>/`
5. Select it in `~/.codex/config.toml`:

```toml
[tui]
pet = "custom:<pet-id>"
```

For `pets/kunkun-pixel-silver`, use the committed manifests and root
`spritesheet.webp`; do not treat it as a raw asset pack only.
