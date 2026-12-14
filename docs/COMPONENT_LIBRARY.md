# Component Library Specification — Privacy Messaging Platform

**Document ID:** `COMP-LIB-001`  
**Phase:** `PHASE 02 — UI/UX Design & Frontend Foundation`  
**Location:** `src/components/ui/` & `src/components/feedback/`

---

## 1. Core Reusable Component Catalog

| Component | File | Variants / Features | Accessibility Contract |
|---|---|---|---|
| **Button** | `Button.tsx` | `primary`, `secondary`, `ghost`, `danger`; sizes `sm`, `md`, `lg`; `loading` + `leftIcon`/`rightIcon` | Native `<button>`, `aria-busy`, focus-visible ring, disabled guard |
| **IconButton** | `IconButton.tsx` | `ghost`, `subtle`, `primary`, `danger`; sizes `sm` (`32px`), `md` (`38px`), `lg` (`44px` touch) | **Mandatory `label` prop** (`aria-label` + native/tooltip association) |
| **Input** | `Input.tsx` | Label, helper text, error text, left/right adornment, `sm`/`md` | Auto-generated `id`, `aria-invalid`, `aria-describedby` linked to error/help |
| **SearchField** | `SearchField.tsx` | Debounce-ready controlled input, leading search icon, accessible clear button | `type="search"`, `aria-label`, Escape/button clears text cleanly |
| **Avatar** | `Avatar.tsx` | `xs`, `sm`, `md`, `lg`; crisp initials fallback or image with `onError` fallback; **never rendered inside ordinary group member lists** | `role="img"` / `aria-label`, explicit aspect ratio preventing CLS |
| **Badge** | `Badge.tsx` | `neutral`, `accent`, `success`, `warning`, `danger`; pill & compact sizes | High-contrast semantic pair; tabular numerals for counters |
| **Tooltip** | `Tooltip.tsx` | Top/bottom/left/right placement; hover + keyboard focus trigger; Escape dismiss | `role="tooltip"` linked via `aria-describedby` |
| **DropdownMenu** | `DropdownMenu.tsx` | Align left/right; item icons, dividers, destructive item variant | `aria-haspopup="menu"`, `aria-expanded`, `ArrowUp`/`ArrowDown`/`Home`/`End`/`Escape` |
| **Dialog** | `Dialog.tsx` | `sm`, `md`, `lg` max widths; backdrop click & Escape dismiss; footer slot | `role="dialog"`, `aria-modal="true"`, `aria-labelledby`, focus trap & restore |
| **Drawer** | `Drawer.tsx` | Right or left slide-over panel; mobile full-height sheet adaptation | `role="dialog"`, `aria-modal="true"`, focus trap, Escape dismiss, body scroll lock |
| **Toast** | `ToastContext.tsx` / `ToastViewport.tsx` | `info`, `success`, `warning`, `danger`; auto-dismiss with manual close | `aria-live="polite"` / `role="alert"`, pause-on-hover/focus |
| **Tabs** | `Tabs.tsx` | Underline & segmented variants; keyboard roving focus | `role="tablist"`, `role="tab"`, `aria-selected`, `role="tabpanel"` |
| **NavItem** | `NavItem.tsx` | Rail icon+label (compact desktop), sidebar row, and mobile bottom bar mode | `aria-current="page"`, unread badge slot |
| **EmptyState** | `EmptyState.tsx` | Icon, concise title, descriptive copy, optional primary/secondary `Button` actions | Semantic heading hierarchy |
| **Skeleton** | `Skeleton.tsx` | `Skeleton`, `ListRowSkeleton`, `WorkspaceSkeleton` presets | `aria-hidden="true"` inside `aria-busy` containers |
| **ErrorState** | `ErrorState.tsx` | Inline or full-pane recovery state with retry action | `role="alert"` |
| **ConfirmationDialog** | `ConfirmationDialog.tsx` | Built on `Dialog`; `default` & `danger` confirm styles; loading state support | Focus defaults safely on Cancel for destructive actions |
| **ErrorBoundary** | `ErrorBoundary.tsx` | Top-level React render error boundary with recovery reset action | `role="alert"`, never displays raw stack traces in production UI |
