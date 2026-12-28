// Clash Verge Rev 订阅扩展脚本。仅调整已有的“自动选择”组。
function main(config, profileName) {
  const groups = config["proxy-groups"];
  if (!Array.isArray(groups) || !Array.isArray(config.proxies)) return config;

  const auto = groups.find(g => g && g.name === "自动选择" && g.type === "url-test");
  if (!auto) return config;

  // 部分订阅将流量、到期时间等提示也列在 proxies 中。
  const notice = /^(?:剩余流量|套餐到期|到期时间|距离下次重置|下次重置|流量重置|订阅到期)/;
  const names = new Set();
  for (const proxy of config.proxies) {
    const name = proxy && proxy.name;
    if (typeof name === "string" && name.trim() && !notice.test(name.trim())) {
      names.add(name);
    }
  }
  if (!names.size) return config;

  // 沿用原测速网址。大容差可减少由延迟波动引起的切换。
  auto.proxies = Array.from(names);
  auto.interval = 60;
  auto.timeout = 5000;
  auto.tolerance = 10000;
  auto["max-failed-times"] = 2;
  auto.lazy = true;
  return config;
}
