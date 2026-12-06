/* 仅用于 GitHub Pages 静态预览：用内存数据模拟只读接口。 */
(function () {
  try {
    localStorage.removeItem('studio.adultUnlocked');
    localStorage.setItem('studio.nsfw', '0');
  } catch (e) { /* 忽略 */ }

  const prompts = [
    { name: 'demo_edit_1.txt', title: '车窗晨光换衣', category: '换衣',
      description: '保留人物、姿势和车内光线，只替换成米白色针织连衣裙。',
      preview: 'Keep the original pose, light and background; change the outfit to a cream knit dress.',
      text: 'Keep the original person, pose, facial features, hairstyle, lighting and car interior background. Change only the outfit to a cream knit dress with natural fabric folds. Keep realistic skin texture and consistent daylight.',
      example: 'samples/sample-1.webp', nsfw: false },
    { name: 'demo_edit_2.txt', title: '街角大衣改色', category: '换衣',
      description: '把米色大衣改成深灰色，其他保持不变。',
      preview: 'Recolor the coat to charcoal grey while keeping everything else unchanged.',
      text: 'Keep the original person, pose, hair, street background and lighting. Change the coat color to charcoal grey, keeping the same cut and fabric texture. Do not alter the face or body proportions.',
      example: 'samples/sample-2.webp', nsfw: false },
    { name: 'demo_edit_3.txt', title: '秋日肖像润色', category: '改图',
      description: '轻微提亮肤色和发丝，保留自然质感。',
      preview: 'Gently enhance skin and hair while keeping a natural look.',
      text: 'Gently improve the portrait: even out skin tone, add subtle hair detail, keep natural pores and realistic lighting. Do not change the identity, pose or background.',
      example: 'samples/sample-3.webp', nsfw: false },
    { name: 'demo_edit_4.txt', title: '花园光线修正', category: '改图',
      description: '把逆光调整为柔和的侧光，保留花朵背景。',
      preview: 'Turn backlight into soft side light without changing the garden.',
      text: 'Keep the original person, pose and garden background. Replace the harsh backlight with soft side light, recover facial detail and preserve natural colors.',
      example: 'samples/sample-4.webp', nsfw: false },
    { name: 'demo_faceswap_1.txt', title: '暖光人像换脸', category: '换脸',
      description: '把人物面部替换为目标人物，保留暖色光线。',
      preview: 'Swap the face while keeping warm light and the original framing.',
      text: 'Replace the face with the reference identity. Match skin tone to the warm lighting, keep the original pose, hair silhouette, clothing and background. Preserve realistic skin texture.',
      example: 'samples/sample-5.webp', nsfw: false },
    { name: 'demo_faceswap_2.txt', title: '冬日街拍换脸', category: '换脸',
      description: '在街拍构图中替换面部，保持外套和背景。',
      preview: 'Swap the face in a winter street portrait; keep the coat and street.',
      text: 'Replace the face with the reference identity while keeping the orange coat, curly hair silhouette, street background and natural winter light. Keep proportions and expression natural.',
      example: 'samples/sample-8.webp', nsfw: false },
    { name: 'demo_compose_1.txt', title: '海边瑜伽姿态', category: '自由组合',
      description: '组合人物、海边场景和全身伸展姿势。',
      preview: 'A full-body beach stretch scene with natural late-afternoon light.',
      text: 'A full-body figure practicing a calm stretching pose on a quiet beach. Natural late-afternoon light, soft shadows, realistic fabric and skin texture. Keep the pose clear and the horizon level.',
      example: 'api/ref_pose_img/demo-pose-2.webp', nsfw: false },
    { name: 'demo_compose_2.txt', title: '林间漫步构图', category: '自由组合',
      description: '人物背对镜头走在林间小路，保留自然光。',
      preview: 'A person walking away on a woodland path in soft daylight.',
      text: 'A person walking away along a narrow woodland path, seen from behind. Soft daylight through leaves, muted green tones, natural posture and realistic clothing folds.',
      example: 'samples/sample-6.webp', nsfw: false },
    { name: 'demo_t2i_1.txt', title: '咖啡馆窗边人像', category: '文生图',
      description: '窗边自然光人像，安静、生活化。',
      preview: 'A quiet window-light portrait in a cafe.',
      text: 'A quiet portrait of a person sitting by a cafe window, soft natural light, neutral knitwear, shallow depth of field, realistic skin texture and a calm everyday mood.',
      example: 'samples/sample-1.webp', nsfw: false },
    { name: 'demo_t2i_2.txt', title: '花园自然光人像', category: '文生图',
      description: '花园里的自然光半身人像，背景有花。',
      preview: 'A natural-light half-body portrait in a flower garden.',
      text: 'A half-body portrait in a flower garden, soft overcast light, natural hair texture, gentle expression, muted greens and warm skin tones, realistic photography style.',
      example: 'samples/sample-4.webp', nsfw: false },
    { name: 'demo_pose_1.txt', title: '海边伸展姿势', category: '智能姿势',
      description: '复现全身伸展姿势，保留人物身份和海边场景。',
      preview: 'Keep identity while reproducing a full-body beach stretch pose.',
      text: 'Keep the reference identity and reproduce the full-body stretching pose exactly. Place the figure on a calm beach with natural daylight, realistic anatomy and consistent clothing.',
      example: 'api/ref_pose_img/demo-pose-2.webp', nsfw: false },
    { name: 'demo_pose_2.txt', title: '岩石冥想姿势', category: '智能姿势',
      description: '人物坐在岩石上冥想，保持姿势和自然光。',
      preview: 'A seated meditation pose on coastal rocks in natural light.',
      text: 'Keep the reference identity and reproduce the seated meditation pose. Place the figure on coastal rocks with soft daylight, realistic posture, natural fabric and a calm atmosphere.',
      example: 'api/ref_pose_img/demo-pose-4.webp', nsfw: false },
    { name: 'demo_i2v_1.txt', title: '车窗光影缓慢推进', category: '图生视频',
      description: '镜头缓慢推进，保留车内光线和人物动作。',
      preview: 'Slow push-in on a window-lit interior, keeping motion subtle.',
      text: 'Slow, steady push-in toward the subject. Keep the original car interior, daylight and clothing consistent. Subtle natural movement only; no cuts or camera shake.',
      example: 'samples/sample-1.webp', nsfw: false },
    { name: 'demo_i2v_2.txt', title: '街角回眸轻移动', category: '图生视频',
      description: '人物轻微回头，镜头保持稳定。',
      preview: 'A subtle head turn in a static street shot.',
      text: 'Keep the camera mostly static while the subject makes a subtle head turn toward the camera. Preserve the street background, coat and natural winter light.',
      example: 'samples/sample-2.webp', nsfw: false },
    { name: 'demo_video_1.txt', title: '海边日落镜头横移', category: '视频',
      description: '镜头从左向右缓慢横移，保持海边光线连续。',
      preview: 'A slow lateral camera move along a beach at sunset.',
      text: 'A slow lateral camera move from left to right along a quiet beach at sunset. Keep light, horizon and subject motion continuous; no cuts or sudden exposure changes.',
      example: 'api/ref_pose_img/demo-pose-5.webp', nsfw: false },
    { name: 'demo_video_2.txt', title: '林间步行跟随镜头', category: '视频',
      description: '跟随人物在林间步行，保持自然节奏。',
      preview: 'A gentle follow shot of a person walking through woodland.',
      text: 'A gentle follow shot behind a person walking along a woodland path. Keep steady pacing, natural daylight and consistent foliage; no rapid camera movement.',
      example: 'samples/sample-6.webp', nsfw: false },
  ];


  const demoHistory = [
    { file: 'demo-history-1.webp', sample: 'samples/sample-1.webp', mode: '智能换衣', route: 'edit', created: '2026-12-06 20:41', secs: 18, title: '示例任务 · 车窗换衣' },
    { file: 'demo-history-2.webp', sample: 'samples/sample-2.webp', mode: '智能换衣', route: 'edit', created: '2026-12-06 20:38', secs: 21, title: '示例任务 · 街角大衣' },
    { file: 'demo-history-3.webp', sample: 'samples/sample-3.webp', mode: '智能换脸', route: 'faceswap', created: '2026-12-06 20:35', secs: 16, title: '示例任务 · 暖光换脸' },
    { file: 'demo-history-4.webp', sample: 'samples/sample-8.webp', mode: '智能换脸', route: 'faceswap', created: '2026-12-06 20:31', secs: 19, title: '示例任务 · 冬日街拍换脸' },
    { file: 'demo-history-5.webp', sample: 'api/ref_pose_img/demo-pose-4.webp', mode: '智能姿势', route: 'pose', created: '2026-12-06 20:27', secs: 24, title: '示例任务 · 岩石冥想' },
    { file: 'demo-history-6.webp', sample: 'samples/sample-6.webp', mode: '智能姿势', route: 'pose', created: '2026-12-06 20:24', secs: 22, title: '示例任务 · 林间漫步' },
    { file: 'demo-history-7.webp', sample: 'samples/sample-5.webp', mode: '自由组合', route: 'compose_none', created: '2026-12-06 20:20', secs: 28, title: '示例任务 · 暖光人像' },
    { file: 'demo-history-8.webp', sample: 'samples/sample-7.webp', mode: '自由组合', route: 'compose_none', created: '2026-12-06 20:16', secs: 26, title: '示例任务 · 墨镜反光' },
  ];

  const demoJobs = demoHistory.map((row, i) => ({
    id: `demo-${String(i + 1).padStart(3, '0')}`,
    mode: row.mode,
    route: row.route,
    created: row.created,
    prompt_template: '示例模板',
    meta: { mode: row.mode, route: row.route, prompt_template: '示例模板', steps: 20, model: '示例模型' },
    params: { steps: 20, model: '示例模型' },
    items: [{
      status: 'done',
      file: row.file,
      gen_seconds: row.secs,
      prompt: row.title,
      prompt_template: '示例模板',
    }],
  }));

  window.demoHistory = demoHistory;

  const portraits = Array.from({ length: 8 }, (_, i) => ({
    name: `demo-avatar-${i + 1}.webp`,
    label: `示例头像 ${String(i + 1).padStart(2, '0')}`,
    category: '示例头像',
    hair: i % 3 === 0 ? '短发' : i % 3 === 1 ? '长发' : '卷发',
    hairstyle: i % 2 === 0 ? '自然' : '卷发',
  }));
  const avatarMeta = {
    categories: ['示例头像'],
    hairs: ['短发', '长发', '卷发'],
    hairstyles: ['自然', '卷发'],
  };

  const poseLabels = ['山巅平衡', '海边后弯', '墙边倒立', '岩石冥想', '海滩静坐', '平板支撑'];
  const poses = poseLabels.map((label, i) => ({
    name: `demo-pose-${i + 1}.webp`,
    label,
    category: '示例姿势',
    view: '正面',
    people: 'single',
    family: 'demo-pose',
    code: `P${String(i + 1).padStart(2, '0')}`,
    personal: false,
    pose_prompt: '保持人物身份，复现参考图中的全身姿势与重心。',
    scene_prompt: '自然光环境，画面干净，保持真实比例。',
    outfit_prompt: '简洁运动装，面料自然垂坠。',
  }));

  const json = (data) => new Response(JSON.stringify(data), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });

  const originalFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const raw = typeof input === 'string' ? input : input.url;
    const url = new URL(raw, location.href);
    const path = url.pathname.replace(/^.*\/api\//, '/api/');
    const method = String((init && init.method) || (typeof input !== 'string' && input.method) || 'GET').toUpperCase();
    if (method === 'GET') {
      if (/^\/api\/prompts$/.test(path)) {
        return Promise.resolve(json({ prompts, categories: [...new Set(prompts.map(p => p.category))] }));
      }
      const single = path.match(/^\/api\/prompts\/([^/]+\.txt)$/);
      if (single) {
        const name = decodeURIComponent(single[1]);
        const prompt = prompts.find(p => p.name === name);
        return Promise.resolve(prompt ? json({ ...prompt, negative: '' }) : json({ error: '提示词不存在' }));
      }
      if (/^\/api\/jobs$/.test(path)) {
        return Promise.resolve(json(demoJobs));
      }
      if (/^\/api\/ref_portraits$/.test(path)) {
        return Promise.resolve(json({ portraits, ...avatarMeta }));
      }
      if (/^\/api\/ref_poses$/.test(path)) {
        return Promise.resolve(json({ poses, categories: ['示例姿势'] }));
      }
    }
    return originalFetch(input, init);
  };
})();
