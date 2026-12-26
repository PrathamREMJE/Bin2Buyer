document.addEventListener("DOMContentLoaded", function () {
    const photoInput = document.querySelector('.seller-pickup-form input[type="file"][name="waste_photo"]');
    const feedback = document.querySelector("[data-upload-feedback]");

    if (!photoInput || !feedback) return;

    photoInput.addEventListener("change", function () {
        const file = photoInput.files && photoInput.files[0];
        if (!file) {
            feedback.textContent = "No photo selected";
            return;
        }

        const sizeInMb = file.size / (1024 * 1024);
        if (file.size > 5 * 1024 * 1024) {
            feedback.textContent = "Selected file is " + sizeInMb.toFixed(1) + " MB. Choose an image no larger than 5 MB.";
            return;
        }
        feedback.textContent = "Selected: " + file.name + " (" + sizeInMb.toFixed(1) + " MB)";
    });
});
