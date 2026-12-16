export type ThemePreference = 'system' | 'light' | 'dark';
export type ResolvedTheme = 'light' | 'dark';

export const THEME_STORAGE_KEY = 'agent.theme';
const DARK_QUERY = '(prefers-color-scheme: dark)';
const THEME_COLORS: Record<ResolvedTheme, string> = {
  light: '#ffffff',
  dark: '#0f172a'
};

function normalize(value: string | null | undefined): ThemePreference {
  return value === 'light' || value === 'dark' ? value : 'system';
}

function readStoredPreference(): ThemePreference {
  try {
    return normalize(localStorage.getItem(THEME_STORAGE_KEY));
  } catch {
    return 'system';
  }
}

class ThemeController {
  preference = $state<ThemePreference>('system');
  systemDark = $state(false);
  resolved = $derived<ResolvedTheme>(
    this.preference === 'system' ? (this.systemDark ? 'dark' : 'light') : this.preference
  );

  private media: MediaQueryList | null = null;
  private initialized = false;

  init(): () => void {
    if (typeof window === 'undefined' || this.initialized) return () => {};
    this.initialized = true;

    this.preference = readStoredPreference();
    this.media = window.matchMedia(DARK_QUERY);
    this.systemDark = this.media.matches;
    this.apply();

    const onMediaChange = (event: MediaQueryListEvent) => {
      this.systemDark = event.matches;
      this.apply();
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key !== THEME_STORAGE_KEY && event.key !== null) return;
      this.preference = readStoredPreference();
      this.apply();
    };

    this.media.addEventListener('change', onMediaChange);
    window.addEventListener('storage', onStorage);

    return () => {
      this.media?.removeEventListener('change', onMediaChange);
      window.removeEventListener('storage', onStorage);
      this.initialized = false;
    };
  }

  setPreference(next: ThemePreference) {
    this.preference = normalize(next);
    try {
      localStorage.setItem(THEME_STORAGE_KEY, this.preference);
    } catch {
      // Storage can be unavailable (private mode); the choice still applies for this session.
    }
    this.apply();
  }

  private apply() {
    if (typeof document === 'undefined') return;
    const dark = this.resolved === 'dark';
    const root = document.documentElement;
    root.classList.toggle('dark', dark);
    root.style.colorScheme = dark ? 'dark' : 'light';
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute('content', THEME_COLORS[this.resolved]);
  }
}

export const theme = new ThemeController();
