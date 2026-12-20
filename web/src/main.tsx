import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import App from './App'
import { SheetProvider } from './components/BottomSheet'
import './index.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <SheetProvider>
      <App />
    </SheetProvider>
  </StrictMode>,
)
