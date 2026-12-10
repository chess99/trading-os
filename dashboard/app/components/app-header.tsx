import Link from "next/link";

interface AppHeaderProps {
  active: "screening" | "dashboard" | "reports" | "industries" | "macro";
}

export function AppHeader({ active }: AppHeaderProps) {
  return (
    <header className="app-header">
      <Link className="brand" href="/" prefetch={false} aria-label="Trading OS 研究决策台首页">
        <span className="brand-mark" aria-hidden="true">
          TO
        </span>
        <span className="brand-copy">
          <strong>Trading OS</strong>
          <span>价值投资研究</span>
        </span>
      </Link>
      <nav className="primary-nav" aria-label="主导航">
        <Link className={(active === "dashboard" || active === "screening") ? "is-active" : ""} href="/" prefetch={false}>
          个股研究
        </Link>
        <Link className={active === "reports" ? "is-active" : ""} href="/reports" prefetch={false}>
          研报库
        </Link>
        <Link className={active === "industries" ? "is-active" : ""} href="/industries" prefetch={false}>
          行业研究
        </Link>
        <Link className={active === "macro" ? "is-active" : ""} href="/macro" prefetch={false}>
          宏观与市场
        </Link>
      </nav>
    </header>
  );
}
