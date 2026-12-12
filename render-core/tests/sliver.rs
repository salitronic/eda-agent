// SPDX-License-Identifier: Apache-2.0
// Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
//! A sliver triangle (7 mm long, a fraction of a micron wide, as a pour's triangulation
//! makes): the point a ray hits it at is on its surface, so a shadow ray from just above
//! does not hit it again (that drew black lines across pours in board photos).
#![allow(clippy::unwrap_used)]

use eda_agent_render::math::V3;
use eda_agent_render::scene::{Material, Scene};

#[test]
fn a_hit_on_a_sliver_triangle_is_on_its_surface() {
    // The triangle from a board's top pour, at the copper's height.
    let v0 = V3::new(-15.80241, -2.71901, 0.012);
    let (e1, e2) = (V3::new(7.3514595, 2.2940102, 0.0), V3::new(7.3552446, 2.3276, 0.0));
    let pos = vec![v0, v0 + e1, v0 + e2];
    let m = Material { base: V3::splat(0.5), roughness: 0.5, metallic: 0.0, emission: V3::default(), texture: -1, coat: 0.0, bump: 0.0, transmission: 0.0, fine_bump: 0.0 };
    let scene = Scene::new(pos, None, None, vec![[0, 1, 2]], vec![0], vec![m], Vec::new());
    // Straight down from far above (a top view's camera), into the sliver.
    let at = v0 + e1 * 0.45 + e2 * 0.45;
    let o = V3::new(at.x, at.y, 181.195);
    let hit = scene.intersect(o, V3::new(0.0, 0.0, -1.0)).unwrap();
    let p = scene.point(&hit);
    assert!((p.z - 0.012).abs() < 1e-5, "{p:?}");
    // A shadow ray from just above it, towards a light up and to the side, is clear.
    let light = V3::new(-0.46073934, -0.29319775, 0.8377079);
    assert!(!scene.occluded(p + V3::new(0.0, 0.0, 1.0) * 1e-4, light, f32::INFINITY));
}
