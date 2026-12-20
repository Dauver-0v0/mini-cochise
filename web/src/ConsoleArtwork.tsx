export function ConsoleArtwork() {
  return (
    <div className="console-art" aria-hidden="true">
      <svg viewBox="0 0 540 400" fill="none" focusable="false">
        <defs>
          <pattern id="console-art-grid" width="26" height="26" patternUnits="userSpaceOnUse">
            <path d="M26 0H0v26" stroke="#292624" strokeWidth=".7" />
          </pattern>
          <linearGradient id="console-art-face" x1="205" y1="95" x2="370" y2="290" gradientUnits="userSpaceOnUse">
            <stop stopColor="#393633" />
            <stop offset="1" stopColor="#191817" />
          </linearGradient>
        </defs>
        <path fill="url(#console-art-grid)" d="M35 41h470v318H35z" />
        <g stroke="#55504a" strokeWidth="1">
          <path d="M35 62V41h23m424 0h23v21M35 338v21h23m424 0h23v-21" />
          <path d="M270 47v302M46 200h448" strokeDasharray="2 7" opacity=".65" />
          <circle cx="270" cy="200" r="135" strokeDasharray="2 8" />
          <path d="M105 200a165 165 0 0 1 165-165m165 165a165 165 0 0 1-165 165" opacity=".55" />
        </g>
        <g stroke="#736960" strokeWidth="1.25" strokeLinejoin="round">
          <path d="M117 177l-36 18v58l32 28 57-23v-57z" fill="#1b1918" />
          <path d="M423 177l36 18v58l-32 28-57-23v-57z" fill="#1b1918" />
          <path d="M149 224l39 37v59l-32-30zM391 224l-39 37v59l32-30z" fill="#211f1d" />
          <path d="M207 110l63-39 63 39 39 57v93l-43 50h-118l-43-50v-93z" fill="#1b1918" />
          <path d="M210 119l60-21 60 21 30 46v80l-47 49h-86l-47-49v-80z" fill="url(#console-art-face)" />
          <path d="M270 98v35m-90 32l45 6m135-6l-45 6m-88 123l11-24m75 24l-11-24" />
          <path d="M245 146h50l23 23v65l-26 31h-44l-26-31v-65z" fill="#161514" />
          <path d="M244 177h52l12 12v31l-15 18h-46l-15-18v-31z" fill="#201a16" />
          <path d="M94 204l39-20 35 22m278-2l-39-20-35 22m-278 33l23 20 36-16m293-4l-23 20-36-16" />
          <path d="M186 187l24 11m-24 0l24 11m-24 0l24 11m144-33l-24 11m24 0l-24 11m24 0l-24 11" />
        </g>
        <g stroke="var(--console-accent)" strokeWidth="1.5">
          <path d="M102 173l41-23h36m182 0h36l41 23M218 323h104" opacity=".75" />
          <path d="M245 196h50m-41 8h32m-41 8h50" />
          <path d="M56 288h43l22-23m363-153h-43l-24 31" opacity=".62" />
          <path d="M251 74l19-11 19 11" />
          <circle cx="56" cy="288" r="3" fill="#121110" />
          <circle cx="484" cy="112" r="3" fill="#121110" />
        </g>
        <path d="M250 196h40v16h-40z" fill="var(--console-accent)" opacity=".12" />
      </svg>
    </div>
  );
}
