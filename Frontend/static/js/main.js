document.addEventListener("DOMContentLoaded", function () {
    const menuButton = document.getElementById("menu-button");
    const mobileMenu = document.getElementById("mobile-menu");

    if (menuButton && mobileMenu) {
        function closeMenu() {
            mobileMenu.hidden = true;
            menuButton.setAttribute("aria-expanded", "false");
            menuButton.setAttribute("aria-label", "Open navigation menu");
        }

        menuButton.addEventListener("click", function () {
            const isOpen = menuButton.getAttribute("aria-expanded") === "true";
            mobileMenu.hidden = isOpen;
            menuButton.setAttribute("aria-expanded", String(!isOpen));
            menuButton.setAttribute("aria-label", isOpen ? "Open navigation menu" : "Close navigation menu");
            if (!isOpen) {
                const firstLink = mobileMenu.querySelector("a");
                if (firstLink) firstLink.focus();
            }
        });

        mobileMenu.querySelectorAll("a").forEach(function (link) {
            link.addEventListener("click", closeMenu);
        });

        document.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && !mobileMenu.hidden) {
                closeMenu();
                menuButton.focus();
            }
        });

        document.addEventListener("click", function (event) {
            if (
                !mobileMenu.hidden &&
                !mobileMenu.contains(event.target) &&
                !menuButton.contains(event.target)
            ) {
                closeMenu();
            }
        });

        window.addEventListener("resize", function () {
            if (window.innerWidth > 900 && !mobileMenu.hidden) closeMenu();
        });
    }

    document.querySelectorAll("[data-password-toggle]").forEach(function (button) {
        button.addEventListener("click", function () {
            const input = document.getElementById(button.dataset.passwordToggle);
            if (!input) return;
            const showPassword = input.type === "password";
            input.type = showPassword ? "text" : "password";
            button.textContent = showPassword ? "Hide" : "Show";
            button.setAttribute("aria-label", showPassword ? "Hide password" : "Show password");
        });
    });

    /* ---------- Shared public header & mobile drawer ---------- */
    const pubHeader = document.getElementById("public-header");
    const pubMenuBtn = document.getElementById("public-menu-button");
    const pubMobileNav = document.getElementById("public-mobile-nav");
    const pubBackdrop = document.getElementById("public-nav-backdrop");

    if (pubHeader) {
        function syncHeaderShadow() {
            const y = window.scrollY || document.documentElement.scrollTop;
            pubHeader.classList.toggle("is-scrolled", y > 8);
        }
        window.addEventListener("scroll", syncHeaderShadow, { passive: true });
        syncHeaderShadow();
    }

    if (pubMenuBtn && pubMobileNav) {
        function setPublicMenu(open) {
            pubMobileNav.hidden = !open;
            if (pubBackdrop) pubBackdrop.hidden = !open;
            pubMenuBtn.setAttribute("aria-expanded", String(open));
            pubMenuBtn.setAttribute("aria-label", open ? "Close navigation menu" : "Open navigation menu");
            document.body.style.overflow = open ? "hidden" : "";
        }

        pubMenuBtn.addEventListener("click", function () {
            const isOpen = pubMenuBtn.getAttribute("aria-expanded") === "true";
            setPublicMenu(!isOpen);
        });

        pubMobileNav.querySelectorAll("a").forEach(function (link) {
            link.addEventListener("click", function () {
                setPublicMenu(false);
            });
        });

        if (pubBackdrop) {
            pubBackdrop.addEventListener("click", function () {
                setPublicMenu(false);
            });
        }

        document.addEventListener("click", function (event) {
            if (
                !pubMobileNav.hidden &&
                !pubMobileNav.contains(event.target) &&
                !pubMenuBtn.contains(event.target) &&
                (!pubHeader || !pubHeader.contains(event.target))
            ) {
                setPublicMenu(false);
            }
        });

        document.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && !pubMobileNav.hidden) {
                setPublicMenu(false);
                pubMenuBtn.focus();
            }
        });

        window.addEventListener("resize", function () {
            if (window.innerWidth > 900 && !pubMobileNav.hidden) {
                setPublicMenu(false);
            }
        });
    }
});
