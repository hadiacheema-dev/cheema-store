import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App.jsx";
import { business } from "./business";
import "./index.css";
import "./ui/usability.css";
import "./ui/simple.css";
import {LanguageProvider} from "./ui/Language";

document.title = business.name;

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <LanguageProvider><App /></LanguageProvider>
  </React.StrictMode>
);
